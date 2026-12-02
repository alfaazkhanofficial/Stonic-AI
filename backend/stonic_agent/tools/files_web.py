"""Generic file and web building blocks."""
import asyncio
import hashlib
import html
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx

from ..config import get_secret
from .registry import Tool
from . import winapi

def known_folder(name: str) -> Path:
    name = name.lower()
    if winapi.IS_WIN:
        import ctypes, uuid
        from ctypes import wintypes
        ids = {"desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641", "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
               "downloads": "374DE290-123F-4565-9164-39C4925E467B", "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB"}
        if name in ids:
            g = uuid.UUID(ids[name]); b = g.bytes_le
            guid = (ctypes.c_ubyte * 16).from_buffer_copy(b)
            p = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p)) == 0:
                return Path(p.value)
    return Path.home() / name.capitalize()

_TOKEN = re.compile(r"^(?:%|~|\$)?(desktop|documents|downloads|pictures)(?:%)?(?:[\\/]|$)", re.I)

def resolve_path(p: str) -> Path:
    p = (p or "").strip().strip('"')
    m = _TOKEN.match(p)
    if m: return known_folder(m.group(1)) / p[m.end():]
    return Path(os.path.expandvars(os.path.expanduser(p)))

_BLOCKED = [r"c:\windows", r"c:\program files", r"c:\program files (x86)", "/etc", "/bin", "/usr", "/boot", "/sys"]

def _blocked(p: Path) -> str | None:
    s = str(p).lower()
    for b in _BLOCKED:
        if s == b or s.startswith(b + os.sep) or s.startswith(b + "/"): return f"writing under {b} is not allowed"
    return None

def _write_text(args, ctx):
    p = resolve_path(args["path"]); content = args["content"]
    why = _blocked(p)
    if why: return {"ok": False, "error": why, "evidence": {}}
    if p.exists() and not args.get("overwrite", False):
        return {"ok": False, "error": f"{p} already exists; set overwrite=true to replace it", "evidence": {"exists": True}}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    back = p.read_text(encoding="utf-8")                  # verification: read back what was actually written
    ok = back == content and p.stat().st_size > 0
    return {"ok": ok, "summary": f"Wrote {p}", "evidence": {"path": str(p), "bytes": p.stat().st_size, "sha256": hashlib.sha256(back.encode()).hexdigest()[:16], "readback_matches": ok, "preview": back[:200]},
            "data": {"path": str(p)}}

def _reconcile_write(args):
    p = resolve_path(args["path"])
    if p.exists() and p.read_text(encoding="utf-8", errors="ignore") == args["content"]:
        return {"ok": True, "summary": f"{p} already contains the expected content (reconciled after restart)",
                "evidence": {"path": str(p), "bytes": p.stat().st_size, "reconciled": True}, "data": {"path": str(p)}}
    return None

def _read_text(args, ctx):
    p = resolve_path(args["path"])
    if not p.exists(): return {"ok": False, "error": f"{p} does not exist", "evidence": {}}
    t = p.read_text(encoding="utf-8", errors="replace")[: int(args.get("max_chars", 20000))]
    return {"ok": True, "summary": f"Read {p}", "evidence": {"path": str(p), "chars": len(t)}, "data": {"text": t}}

def _list_dir(args, ctx):
    p = resolve_path(args["path"])
    if not p.is_dir(): return {"ok": False, "error": f"{p} is not a directory", "evidence": {}}
    since = float(args.get("modified_after", 0))
    items = []
    for c in p.iterdir():
        try: st = c.stat()
        except OSError: continue
        if st.st_mtime >= since: items.append({"name": c.name, "dir": c.is_dir(), "bytes": st.st_size, "modified": st.st_mtime, "path": str(c)})
    items.sort(key=lambda x: -x["modified"])
    return {"ok": True, "summary": f"{len(items)} entries in {p}", "evidence": {"path": str(p), "count": len(items)}, "data": {"items": items[:int(args.get('limit', 50))]}}

def _html_text(raw: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
    if m: title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    raw = re.sub(r"<(script|style|noscript|svg)[\s\S]*?</\1>", " ", raw, flags=re.I)
    raw = re.sub(r"<[^>]+>", " ", raw)
    return title, re.sub(r"\s+", " ", html.unescape(raw)).strip()

async def _fetch(args, ctx):
    url = args["url"]
    if urlparse(url).scheme not in ("http", "https"): return {"ok": False, "error": "only http/https URLs are allowed", "evidence": {}}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 StonicAI"}) as c:
        r = await c.get(url)
    title, text = _html_text(r.text[:1_500_000]) if "html" in r.headers.get("content-type", "") else ("", r.text[:200000])
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {"ok": r.status_code < 400, "summary": f"GET {url} -> {r.status_code}", "error": None if r.status_code < 400 else f"HTTP {r.status_code}",
            "evidence": {"url": str(r.url), "status": r.status_code, "retrieved_at": now, "title": title, "snippet": text[:240]},
            "data": {"title": title, "text": text[: int(args.get("max_chars", 6000))], "retrieved_at": now, "url": str(r.url)}}

async def _search(args, ctx):
    q, n = args["query"], int(args.get("max_results", 6))
    s = ctx["settings"]()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if s.get("search_provider") == "tavily" and get_secret("search_api_key"):
        async with httpx.AsyncClient(timeout=25) as c:
            r = await c.post("https://api.tavily.com/search", json={"api_key": get_secret("search_api_key"), "query": q, "max_results": n})
        if r.status_code >= 400: return {"ok": False, "error": f"search provider HTTP {r.status_code}", "evidence": {}}
        res = [{"title": x.get("title"), "url": x.get("url"), "snippet": (x.get("content") or "")[:300]} for x in r.json().get("results", [])]
    else:
        async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 StonicAI"}) as c:
            r = await c.get("https://html.duckduckgo.com/html/?q=" + quote_plus(q))
        if r.status_code >= 400: return {"ok": False, "error": f"search HTTP {r.status_code}", "evidence": {}}
        res = []
        for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=class="result__a"|$)', r.text, re.S):
            href = html.unescape(m.group(1))
            if "uddg=" in href: href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
            sn = re.search(r'result__snippet[^>]*>(.*?)</a>', m.group(3), re.S)
            res.append({"title": html.unescape(re.sub("<[^>]+>", "", m.group(2))).strip(), "url": href,
                        "snippet": html.unescape(re.sub("<[^>]+>", "", sn.group(1))).strip() if sn else ""})
            if len(res) >= n: break
    return {"ok": bool(res), "error": None if res else "no results (search page may have changed or blocked the request)",
            "summary": f"{len(res)} results for '{q}'", "evidence": {"query": q, "retrieved_at": now, "count": len(res), "top": [x["url"] for x in res[:3]]},
            "data": {"results": res, "retrieved_at": now}}

async def _deep_research(args, ctx):
    """Perform a bounded multi-query web research pass with source retrieval."""
    topic = args["query"].strip()
    n = max(3, min(int(args.get("max_results", 6)), 10))
    pages = max(2, min(int(args.get("max_pages", 5)), 8))
    queries = [topic, f"{topic} latest developments", f"{topic} specifications evidence"]
    all_results, seen = [], set()
    for q in queries:
        r = await _search({"query": q, "max_results": n}, ctx)
        if not r.get("ok"):
            continue
        for item in r.get("data", {}).get("results", []):
            u = item.get("url")
            if u and u not in seen:
                seen.add(u)
                all_results.append(item)
    sources = []
    for item in all_results[:pages]:
        r = await _fetch({"url": item["url"], "max_chars": int(args.get("max_chars_per_source", 4500))}, ctx)
        if r.get("ok"):
            sources.append({
                "title": r["data"].get("title") or item.get("title"),
                "url": r["data"].get("url") or item["url"],
                "retrieved_at": r["data"].get("retrieved_at"),
                "text": r["data"].get("text", "")
            })
    ok = bool(sources)
    return {
        "ok": ok,
        "summary": f"Deep research gathered {len(sources)} source(s) for '{topic}'",
        "error": None if ok else "Deep research could not retrieve usable sources",
        "evidence": {"query": topic, "queries": queries, "source_count": len(sources), "urls": [x["url"] for x in sources]},
        "data": {"topic": topic, "sources": sources}
    }

async def _wait(args, ctx):
    await asyncio.sleep(min(float(args["seconds"]), 30))
    return {"ok": True, "summary": f"waited {args['seconds']}s", "evidence": {}}

def register(reg):
    S = lambda **p: {"type": "object", "properties": p, "required": [k for k, v in p.items() if v.pop("_req", False)]}
    reg.register(Tool("fs.write_text", "Create or overwrite a UTF-8 text file (e.g. a .txt report) and verify it by reading it back. Path may start with Desktop/, Documents/, Downloads/ or Pictures/.",
        S(path={"type": "string", "_req": True}, content={"type": "string", "_req": True}, overwrite={"type": "boolean"}), _write_text,
        resources=["file:{path}"], side_effects="creates/overwrites a file", risk="medium", reconcile=_reconcile_write,
        verification="file exists, readback matches"))
    reg.register(Tool("fs.read_text", "Read a UTF-8 text file.", S(path={"type": "string", "_req": True}, max_chars={"type": "integer"}), _read_text, idempotent=True))
    reg.register(Tool("fs.list_dir", "List a directory, newest first; modified_after (epoch seconds) filters for files created/changed after an action (use to verify a saved photo/download).",
        S(path={"type": "string", "_req": True}, modified_after={"type": "number"}, limit={"type": "integer"}), _list_dir, idempotent=True))
    reg.register(Tool("web.fetch", "Fetch a web page over HTTP and return readable text, title, URL and retrieval time (for time-sensitive facts, keep url+retrieved_at as the source).",
        S(url={"type": "string", "_req": True}, max_chars={"type": "integer"}), _fetch, idempotent=True, timeout_s=40))
    reg.register(Tool("web.search", "Search the web and return result titles, URLs and snippets with retrieval time.",
        S(query={"type": "string", "_req": True}, max_results={"type": "integer"}), _search, idempotent=True, timeout_s=40))
    reg.register(Tool("research.deep", "Run a bounded multi-query research pass, retrieve several source pages, and return source-backed evidence for later synthesis.",
        S(query={"type": "string", "_req": True}, max_results={"type": "integer"}, max_pages={"type": "integer"}, max_chars_per_source={"type": "integer"}), _deep_research, idempotent=True, timeout_s=120))
    reg.register(Tool("util.wait", "Wait a number of seconds (max 30), e.g. for an app or page to finish loading.", S(seconds={"type": "number", "_req": True}), _wait, idempotent=True))
