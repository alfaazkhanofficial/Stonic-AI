"""Thin Windows layer (ctypes + optional pywinauto/mss/pyautogui). Everything degrades to 'unavailable' off Windows."""
import sys
import time
from pathlib import Path

IS_WIN = sys.platform == "win32"

def _need_win() -> tuple[bool, str]:
    return (True, "") if IS_WIN else (False, "Requires Windows")

def module_ok(name: str) -> tuple[bool, str]:
    if not IS_WIN: return False, "Requires Windows"
    try:
        __import__(name); return True, ""
    except Exception as e:
        return False, f"python package '{name}' not installed ({type(e).__name__})"

if IS_WIN:
    import ctypes
    from ctypes import wintypes
    try: ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor DPI aware: pixel coordinates match screenshots
    except Exception:
        try: ctypes.windll.user32.SetProcessDPIAware()
        except Exception: pass
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32

    def list_windows(only_visible: bool = True) -> list[dict]:
        out = []
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            if only_visible and not user32.IsWindowVisible(hwnd): return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n == 0: return True
            buf = ctypes.create_unicode_buffer(n + 1); user32.GetWindowTextW(hwnd, buf, n + 1)
            pid = wintypes.DWORD(); user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            rect = wintypes.RECT(); user32.GetWindowRect(hwnd, ctypes.byref(rect))
            out.append({"hwnd": int(hwnd), "title": buf.value, "pid": pid.value, "process": _proc_name(pid.value),
                        "rect": [rect.left, rect.top, rect.right, rect.bottom], "foreground": int(user32.GetForegroundWindow()) == int(hwnd)})
            return True
        user32.EnumWindows(cb, 0)
        return out

    def _proc_name(pid: int) -> str:
        h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h: return ""
        try:
            buf = ctypes.create_unicode_buffer(1024); size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)): return Path(buf.value).name
        finally: kernel32.CloseHandle(h)
        return ""

    def close_window(hwnd: int) -> bool:
        # Ask the target application to close normally (WM_CLOSE), then verify it disappears.
        if not user32.IsWindow(hwnd): return False
        user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not user32.IsWindow(hwnd): return True
            time.sleep(0.05)
        return not bool(user32.IsWindow(hwnd))

    def focus_window(hwnd: int) -> bool:
        if user32.IsIconic(hwnd): user32.ShowWindow(hwnd, 9)
        user32.keybd_event(0x12, 0, 0, 0); user32.keybd_event(0x12, 0, 2, 0)  # Alt tap allows foreground change
        user32.SetForegroundWindow(hwnd); time.sleep(0.15)
        return int(user32.GetForegroundWindow()) == hwnd

    def displays() -> list[dict]:
        try:
            import mss
            with mss.mss() as s:
                return [{"index": i, "left": m["left"], "top": m["top"], "width": m["width"], "height": m["height"]} for i, m in enumerate(s.monitors) if i > 0]
        except Exception:
            return [{"index": 0, "left": 0, "top": 0, "width": user32.GetSystemMetrics(0), "height": user32.GetSystemMetrics(1)}]
else:
    def list_windows(only_visible: bool = True) -> list[dict]: return []
    def close_window(hwnd: int) -> bool: return False
    def focus_window(hwnd: int) -> bool: return False
    def displays() -> list[dict]: return []
