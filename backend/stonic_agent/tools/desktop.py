"""Real Windows computer control: app discovery/launch, window enumeration, UI Automation, screenshots, mouse/keyboard.
Shell commands are never used to drive applications. All shared-input tools declare the 'desktop' resource so the scheduler serializes them."""
import asyncio
import os
import re
import subprocess
import time
import webbrowser
from pathlib import Path

from . import winapi
from .registry import Tool

win_ok = winapi._need_win
_cache: dict = {"t": 0, "apps": []}

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

def _scan_apps() -> list[dict]:
    if time.time() - _cache["t"] < 300 and _cache["apps"]: return _cache["apps"]
    apps: list[dict] = []
    roots = [Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
             Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
    for r in roots:
        if r.is_dir():
            for p in r.rglob("*.lnk"):
                apps.append({"name": p.stem, "kind": "shortcut", "target": str(p)})
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as k:
                    for i in range(winreg.QueryInfoKey(k)[0]):
                        n = winreg.EnumKey(k, i)
                        try:
                            with winreg.OpenKey(k, n) as sk:
                                apps.append({"name": Path(n).stem, "kind": "exe", "target": winreg.QueryValueEx(sk, "")[0].strip('"')})
                        except OSError: pass
            except OSError: pass
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "") as k:       # registered URL protocols (e.g. UWP apps like Camera)
            for i in range(winreg.QueryInfoKey(k)[0]):
                try:
                    n = winreg.EnumKey(k, i)
                    if ":" in n or n.startswith("."): continue
                    with winreg.OpenKey(k, n) as sk:
                        winreg.QueryValueEx(sk, "URL Protocol")
                        apps.append({"name": n, "kind": "uri", "target": n + ":"})
                except OSError: pass
    except Exception: pass
    try:                                                              # packaged (Store/UWP) apps via the AppsFolder shell namespace
        import win32com.client
        ns = win32com.client.Dispatch("Shell.Application").Namespace("shell:AppsFolder")
        for it in ns.Items():
            apps.append({"name": it.Name, "kind": "aumid", "target": "shell:AppsFolder\\" + it.Path})
    except Exception: pass
    _cache.update(t=time.time(), apps=apps)
    return apps

def _rank(query: str, apps: list[dict]) -> list[dict]:
    q = _norm(query); qt = set(q.split()); out = []
    pref = {"aumid": 3, "shortcut": 2, "exe": 2, "uri": 0}
    for a in apps:
        n = _norm(a["name"]); nt = set(n.split())
        if not n: continue
        score = 100 if n == q else 70 if (q in n or n in q) else int(50 * len(qt & nt) / max(1, len(qt)))
        if score >= 40 and not ("uninstall" in n or "readme" in n): out.append({**a, "score": score + pref.get(a["kind"], 0)})
    out.sort(key=lambda x: -x["score"])
    seen, res = set(), []
    for a in out:
        key = (a["name"].lower(), a["kind"])
        if key not in seen: seen.add(key); res.append(a)
    return res[:8]

async def _discover(args, ctx):
    apps = await asyncio.to_thread(_scan_apps)
    found = _rank(args["query"], apps)
    return {"ok": True, "summary": f"{len(found)} launch candidate(s) for '{args['query']}'", "evidence": {"count": len(found), "indexed": len(apps)},
            "data": {"candidates": found, "installed": bool(found)}}

def _launch_target(c: dict) -> None:
    if c["kind"] == "exe": subprocess.Popen([c["target"]], close_fds=True)     # argv list, no shell
    else: os.startfile(c["target"])

async def _launch(args, ctx):
    query = args.get("name") or args.get("uri") or args.get("path") or ""
    before = {w["hwnd"] for w in winapi.list_windows()}
    if args.get("uri"): cand = {"name": args["uri"], "kind": "uri", "target": args["uri"]}
    elif args.get("path"): cand = {"name": Path(args["path"]).stem, "kind": "exe", "target": args["path"]}
    else:
        found = _rank(query, await asyncio.to_thread(_scan_apps))
        if not found:
            return {"ok": False, "error": f"No installed application matched '{query}'. If a legitimate web version exists, use web.search/web.open; do not install software silently.",
                    "evidence": {"installed": False}, "data": {"installed": False}}
        cand = found[0]
    ctx["emit"]("computer.action", {"kind": "launch", "target": cand["name"]})
    try: _launch_target(cand)
    except Exception as e: return {"ok": False, "error": f"launch failed: {e}", "evidence": {"candidate": cand["name"]}}
    toks = set(_norm(query or cand["name"]).split())
    deadline = time.time() + float(args.get("wait_s", 10))
    while time.time() < deadline:
        await asyncio.sleep(0.5)
        ws = winapi.list_windows()
        new = [w for w in ws if w["hwnd"] not in before]
        hit = [w for w in ws if toks & set(_norm(w["title"] + " " + w["process"]).split())] or new
        if hit:
            return {"ok": True, "summary": f"Launched {cand['name']}; window '{hit[0]['title']}' detected",
                    "evidence": {"candidate": cand["name"], "window": hit[0]["title"], "process": hit[0]["process"], "hwnd": hit[0]["hwnd"]}, "data": {"hwnd": hit[0]["hwnd"], "title": hit[0]["title"]}}
    return {"ok": False, "error": f"Launched {cand['name']} but no matching window appeared within the wait; it may still be starting or need permission.", "evidence": {"candidate": cand["name"]}}

def _browser_exe(name: str) -> str | None:
    try:
        import winreg
        exe = {"chrome": "chrome.exe", "edge": "msedge.exe", "firefox": "firefox.exe", "brave": "brave.exe"}.get(name.lower().replace("google ", "").replace("microsoft ", ""), name)
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as k:
                    return winreg.QueryValueEx(k, "")[0].strip('"')
            except OSError: pass
    except Exception: pass
    return None

async def _open_url(args, ctx):
    url = args["url"]
    if not re.match(r"^https?://", url): return {"ok": False, "error": "only http/https URLs", "evidence": {}}
    before = {w["hwnd"]: w["title"] for w in winapi.list_windows()}
    ctx["emit"]("computer.action", {"kind": "open_url", "target": url})
    exe = _browser_exe(args["browser"]) if args.get("browser") else None
    if args.get("browser") and not exe:
        return {"ok": False, "error": f"Browser '{args['browser']}' not found in registered applications.", "evidence": {"installed": False}, "data": {"installed": False}}
    if exe: subprocess.Popen([exe, url], close_fds=True)
    else: webbrowser.open(url)
    if not winapi.IS_WIN:
        return {"ok": True, "summary": f"Requested {url} in default browser (page state cannot be verified on this OS)", "evidence": {"url": url, "verified": False}}
    for _ in range(24):
        await asyncio.sleep(0.5)
        ws = winapi.list_windows()
        chg = [w for w in ws if before.get(w["hwnd"]) != w["title"] and re.search(r"chrome|edge|firefox|brave|opera|browser", w["process"], re.I)]
        if chg: return {"ok": True, "summary": f"Browser window '{chg[0]['title']}' is showing the request", "evidence": {"url": url, "window": chg[0]["title"], "verified": True}, "data": {"hwnd": chg[0]["hwnd"]}}
    return {"ok": False, "error": "Opened the URL but could not confirm a browser window changed", "evidence": {"url": url, "verified": False}}

async def _windows(args, ctx):
    ws = winapi.list_windows()
    q = (args.get("query") or "").lower()
    if q: ws = [w for w in ws if q in (w["title"] + w["process"]).lower()]
    return {"ok": True, "summary": f"{len(ws)} window(s)", "evidence": {"count": len(ws)}, "data": {"windows": ws[:40]}}

async def _close(args, ctx):
    hwnd = int(args["hwnd"])
    before = {w["hwnd"] for w in winapi.list_windows()}
    if hwnd not in before:
        return {"ok": False, "error": f"Window {hwnd} does not exist or is not visible.", "evidence": {"hwnd": hwnd, "closed": False}}
    ctx["emit"]("computer.action", {"kind": "window.close", "target": str(hwnd)})
    ok = winapi.close_window(hwnd)
    gone = not any(w["hwnd"] == hwnd for w in winapi.list_windows())
    return {"ok": bool(ok and gone), "summary": "Window closed" if (ok and gone) else "Window did not close",
            "error": None if (ok and gone) else "Windows/application did not close the window within the verification period.",
            "evidence": {"hwnd": hwnd, "closed": bool(gone)}}

async def _focus(args, ctx):
    ok = winapi.focus_window(int(args["hwnd"]))
    return {"ok": ok, "summary": "focused" if ok else "could not bring window to foreground", "error": None if ok else "Windows refused foreground change", "evidence": {"hwnd": args["hwnd"], "foreground": ok}}

def _uia_window(hwnd: int):
    from pywinauto import Desktop
    return Desktop(backend="uia").window(handle=hwnd)

async def _inspect(args, ctx):
    def run():
        w = _uia_window(int(args["hwnd"])); out = []; limit = int(args.get("max_nodes", 80)); depth = int(args.get("max_depth", 4))
        def walk(el, d):
            if len(out) >= limit or d > depth: return
            for c in el.children():
                if len(out) >= limit: return
                i = c.element_info
                if i.name or i.automation_id: out.append({"name": i.name, "type": i.control_type, "automation_id": i.automation_id, "enabled": i.enabled, "rect": [i.rectangle.left, i.rectangle.top, i.rectangle.right, i.rectangle.bottom]})
                walk(c, d + 1)
        walk(w, 0); return out
    nodes = await asyncio.to_thread(run)
    return {"ok": True, "summary": f"{len(nodes)} UI elements", "evidence": {"count": len(nodes)}, "data": {"elements": nodes}}

async def _ui_act(args, ctx):
    ctx["emit"]("computer.action", {"kind": "ui." + args["action"], "target": args.get("name") or args.get("automation_id")})
    def run():
        w = _uia_window(int(args["hwnd"])); crit = {}
        if args.get("name"): crit["title_re"] = ".*" + re.escape(args["name"]) + ".*"
        if args.get("automation_id"): crit["auto_id"] = args["automation_id"]
        if args.get("control_type"): crit["control_type"] = args["control_type"]
        el = w.child_window(**crit).wrapper_object() if crit else w
        a = args["action"]
        if a == "click":
            try: el.invoke()
            except Exception: el.click_input()
        elif a == "set_text": el.set_edit_text(args.get("text", ""))
        elif a == "type": el.type_keys(args.get("text", ""), with_spaces=True)
        elif a == "toggle": el.toggle()
        elif a == "focus": el.set_focus()
        else: raise ValueError("unknown action")
        return el.window_text()
    try: txt = await asyncio.to_thread(run)
    except Exception as e: return {"ok": False, "error": f"UI action failed: {type(e).__name__}: {str(e)[:160]}", "evidence": {}}
    return {"ok": True, "summary": f"{args['action']} on '{txt or args.get('name') or args.get('automation_id')}'", "evidence": {"action": args["action"], "element": txt}}

async def _capture(args, ctx):
    import mss, mss.tools
    out = Path(args.get("path") or (ctx["data_dir"] / "captures" / f"cap-{int(time.time()*1000)}.png")); out.parent.mkdir(parents=True, exist_ok=True)
    def run():
        with mss.mss() as s:
            mon = s.monitors[int(args.get("display", 1))]
            img = s.grab(mon); mss.tools.to_png(img.rgb, img.size, output=str(out)); return img.size
    size = await asyncio.to_thread(run)
    return {"ok": out.exists() and out.stat().st_size > 0, "summary": f"Screenshot {size[0]}x{size[1]}", "evidence": {"path": str(out), "width": size[0], "height": size[1], "bytes": out.stat().st_size}, "data": {"path": str(out)}}

async def _ocr(args, ctx):
    import pytesseract
    from PIL import Image
    txt = await asyncio.to_thread(lambda: pytesseract.image_to_string(Image.open(args["path"])))
    return {"ok": True, "summary": f"OCR {len(txt)} chars", "evidence": {"chars": len(txt)}, "data": {"text": txt[:8000]}}

def _pag():
    import pyautogui
    pyautogui.FAILSAFE = True; pyautogui.PAUSE = 0.05
    return pyautogui

def _in_bounds(x, y) -> bool:
    return any(d["left"] <= x < d["left"] + d["width"] and d["top"] <= y < d["top"] + d["height"] for d in winapi.displays())

def _typed(text: str) -> None:
    import ctypes
    from ctypes import wintypes
    class KI(ctypes.Structure): _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]
    class IN(ctypes.Structure):
        class U(ctypes.Union): _fields_ = [("ki", KI), ("pad", ctypes.c_byte * 32)]
        _anonymous_ = ("u",); _fields_ = [("type", wintypes.DWORD), ("u", U)]
    for ch in text:
        for flag in (0x4, 0x4 | 0x2):
            i = IN(type=1); i.ki = KI(0, ord(ch), flag, 0, None)
            ctypes.windll.user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(i))
        time.sleep(0.01)

async def _in_click(args, ctx):
    x, y = int(args["x"]), int(args["y"])
    if not _in_bounds(x, y): return {"ok": False, "error": f"({x},{y}) is outside every display", "evidence": {}}
    ctx["emit"]("computer.action", {"kind": "click", "x": x, "y": y, "button": args.get("button", "left")})
    await asyncio.to_thread(lambda: _pag().click(x, y, clicks=int(args.get("clicks", 1)), button=args.get("button", "left")))
    return {"ok": True, "summary": f"clicked ({x},{y}); observe the screen to confirm the effect", "evidence": {"x": x, "y": y, "state_change_verified": False}}

async def _in_type(args, ctx):
    ctx["emit"]("computer.action", {"kind": "type", "chars": len(args["text"])})
    await asyncio.to_thread(_typed, args["text"])
    return {"ok": True, "summary": f"typed {len(args['text'])} chars; verify field contents", "evidence": {"chars": len(args["text"]), "state_change_verified": False}}

async def _in_hotkey(args, ctx):
    ctx["emit"]("computer.action", {"kind": "hotkey", "keys": args["keys"]})
    await asyncio.to_thread(lambda: _pag().hotkey(*args["keys"]))
    return {"ok": True, "summary": "pressed " + "+".join(args["keys"]), "evidence": {"keys": args["keys"], "state_change_verified": False}}

async def _in_scroll(args, ctx):
    await asyncio.to_thread(lambda: _pag().scroll(int(args["amount"])))
    return {"ok": True, "summary": f"scrolled {args['amount']}", "evidence": {}}

async def _in_drag(args, ctx):
    pts = [int(args[k]) for k in ("x1", "y1", "x2", "y2")]
    if not (_in_bounds(pts[0], pts[1]) and _in_bounds(pts[2], pts[3])): return {"ok": False, "error": "drag point outside displays", "evidence": {}}
    ctx["emit"]("computer.action", {"kind": "drag", "x": pts[0], "y": pts[1], "x2": pts[2], "y2": pts[3]})
    def run():
        p = _pag(); p.moveTo(pts[0], pts[1]); p.dragTo(pts[2], pts[3], duration=0.4, button="left")
    await asyncio.to_thread(run)
    return {"ok": True, "summary": "dragged", "evidence": {"from": pts[:2], "to": pts[2:], "state_change_verified": False}}

def _S(**p):
    req = [k for k, v in p.items() if v.pop("_req", False)]
    return {"type": "object", "properties": p, "required": req}

def register(reg):
    W = win_ok
    mod = lambda m: (lambda: winapi.module_ok(m))
    reg.register(Tool("app.discover", "Find installed applications (Start Menu, registered apps, Store apps, URL protocols) matching a name; tells you whether an app is installed.", _S(query={"type": "string", "_req": True}), _discover, check=W, idempotent=True))
    reg.register(Tool("app.launch", "Launch an installed application by name (or exe path / URI) using native launch APIs and verify its window appears. Returns installed=false if not installed.", _S(name={"type": "string"}, path={"type": "string"}, uri={"type": "string"}, wait_s={"type": "number"}), _launch, check=W, resources=["desktop"], side_effects="starts a program", timeout_s=40,
        reconcile=lambda a: None, verification="a matching window appears"))
    reg.register(Tool("web.open", "Open an http(s) URL in the default (or named) browser window and verify the browser window changed. browser: chrome|edge|firefox|brave.", _S(url={"type": "string", "_req": True}, browser={"type": "string"}), _open_url, resources=["desktop"], side_effects="opens a browser tab", timeout_s=30))
    reg.register(Tool("window.list", "List visible top-level windows (hwnd, title, process, rect, foreground).", _S(query={"type": "string"}), _windows, check=W, idempotent=True))
    reg.register(Tool("window.focus", "Bring a window to the foreground by hwnd.", _S(hwnd={"type": "integer", "_req": True}), _focus, check=W, resources=["desktop"]))
    reg.register(Tool("window.close", "Close a visible top-level window gracefully by hwnd and verify that it disappears. Never force-kills the process.", _S(hwnd={"type": "integer", "_req": True}), _close, check=W, resources=["desktop"], side_effects="closes a window", risk="medium", timeout_s=8, verification="window no longer exists"))
    reg.register(Tool("ui.inspect", "Read the UI Automation accessibility tree of a window (names, types, automation IDs, rects). Prefer this before pixel clicking.", _S(hwnd={"type": "integer", "_req": True}, max_depth={"type": "integer"}, max_nodes={"type": "integer"}), _inspect, check=mod("pywinauto"), idempotent=True))
    reg.register(Tool("ui.act", "Act on a UI Automation element: action=click|set_text|type|toggle|focus, found by name/automation_id/control_type inside window hwnd.", _S(hwnd={"type": "integer", "_req": True}, action={"type": "string", "_req": True}, name={"type": "string"}, automation_id={"type": "string"}, control_type={"type": "string"}, text={"type": "string"}), _ui_act, check=mod("pywinauto"), resources=["desktop"], side_effects="changes UI state"))
    reg.register(Tool("screen.capture", "Capture a screenshot of a display to a PNG file (display index starts at 1).", _S(display={"type": "integer"}, path={"type": "string"}), _capture, check=mod("mss"), idempotent=True))
    reg.register(Tool("screen.ocr", "OCR text from an image file (requires Tesseract).", _S(path={"type": "string", "_req": True}), _ocr, check=mod("pytesseract"), idempotent=True))
    reg.register(Tool("input.click", "Mouse click at absolute screen pixel coordinates grounded to the latest screenshot.", _S(x={"type": "integer", "_req": True}, y={"type": "integer", "_req": True}, button={"type": "string"}, clicks={"type": "integer"}), _in_click, check=mod("pyautogui"), resources=["desktop"], side_effects="clicks on screen"))
    reg.register(Tool("input.type", "Type text into the focused control.", _S(text={"type": "string", "_req": True}), _in_type, check=W, resources=["desktop"], side_effects="types text"))
    reg.register(Tool("input.hotkey", "Press a key combination, e.g. [\"ctrl\",\"l\"].", _S(keys={"type": "array", "_req": True}), _in_hotkey, check=mod("pyautogui"), resources=["desktop"], side_effects="keypress"))
    reg.register(Tool("input.scroll", "Scroll the mouse wheel (positive up).", _S(amount={"type": "integer", "_req": True}), _in_scroll, check=mod("pyautogui"), resources=["desktop"]))
    reg.register(Tool("input.drag", "Drag the mouse from (x1,y1) to (x2,y2).", _S(x1={"type": "integer", "_req": True}, y1={"type": "integer", "_req": True}, x2={"type": "integer", "_req": True}, y2={"type": "integer", "_req": True}), _in_drag, check=mod("pyautogui"), resources=["desktop"], side_effects="drags on screen"))
