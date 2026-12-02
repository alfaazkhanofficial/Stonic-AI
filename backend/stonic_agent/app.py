"""STONIC agent service: authenticated loopback HTTP + WebSocket API. Owns task truth, lifecycle, orb state and persistence."""
import asyncio
import hmac
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from collections import deque

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

from . import __version__
from .config import DEFAULT_SETTINGS, SECRET_NAMES, data_dir, get_secret, secret_status, set_secret
from .db import DB, uid
from .events import EventBus
from .memory import Memory
from .models.provider import ModelClient, ProviderError, parse_json
from .planner import Planner
from .redact import RedactFilter, redact
from .scheduler import Scheduler, TERMINAL
from .subagents import run_subagent
from .tools import desktop, diagram, files_web, winapi
from .skills import SkillManager
from .tools.registry import Registry, Tool

MAX_BODY = 12_000_000

class Core:
    def __init__(self):
        self.data_dir = data_dir()
        self.db = DB(self.data_dir / "stonic.db")
        self.bus = EventBus(self.db)
        self._settings = self.db.get_settings(DEFAULT_SETTINGS)
        self.primary, self.sub = ModelClient(self.settings, "primary"), ModelClient(self.settings, "sub")
        self.memory = Memory(self.db, self.bus.emit)
        self.registry = Registry()
        files_web.register(self.registry); desktop.register(self.registry)
        diagram.register(self.registry, self)
        self.registry.register(Tool("memory.search", "Search local long-term memory for relevant saved facts/preferences/procedures.",
            {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
            lambda a, ctx: {"ok": True, "summary": "memory search", "evidence": {}, "data": {"memories": [{"text": m["text"], "provenance": m["provenance"]} for m in self.memory.search(a["query"], 8)]}}, idempotent=True))
        self.skills = SkillManager(self.db, self.data_dir, self.registry, self.bus.emit)
        self._gate_computer_tools()
        self.planner = Planner(self.primary, self.registry, self.settings, self.memory)
        self.sched = Scheduler(self)
        self.active = False; self.starting = False; self.stopping = False
        self.live = None                                     # Gemini Live voice session (voice_live.LiveVoice) while running
        self.voice_note = "Voice input is off"
        self.visual: dict | None = None                      # latest diagram for the Visual Hub
        self.provider_state: dict[str, dict] = {}            # last real connection test per provider
        self.voice = {"mic": "off", "muted": False, "speaking": False, "error": ""}
        self.start_error = ""; self.provider_issue = ""; self.runtime_issue = ""
        self.log = logging.getLogger("stonic"); self.logs: deque = deque(maxlen=500)
        self._orb = None
        self.bus.subs.add(_OrbWatcher(self))

    def settings(self) -> dict: return self._settings

    COMPUTER_PREFIXES = ("app.", "window.", "ui.", "input.", "screen.", "web.open")

    def _gate_computer_tools(self) -> None:
        """PC control and screen observation are user-controlled switches enforced here (not just in the UI): a gated tool reports
        itself unavailable, so the planner never offers it and the scheduler refuses to run it."""
        for t in self.registry.tools.values():
            if not t.id.startswith(self.COMPUTER_PREFIXES): continue
            def chk(orig=t.check, tid=t.id):
                if not self._settings.get("computer_enabled"): return False, "PC control is off (Settings -> PC control)."
                if tid.startswith("screen.") and not self._settings.get("screen_observation"): return False, "Screen observation is off (Settings -> PC control)."
                return orig()
            t.check = chk

    def set_settings(self, patch: dict) -> dict:
        for k, v in patch.items():
            d = DEFAULT_SETTINGS.get(k)
            if d is None: continue
            numeric = isinstance(d, (int, float)) and not isinstance(d, bool) and isinstance(v, (int, float)) and not isinstance(v, bool)
            if not (numeric or type(v) == type(d)): continue
            if k == "soul": v = {**d, **{a: str(b)[:2000] for a, b in v.items() if a in d}}
            if k in ("max_concurrent_tasks", "max_subagents"): v = max(1, min(8, int(v)))
            self._settings[k] = v; self.db.set_setting(k, v)
        return self._settings

    # chat ----------------------------------------------------------------------------------
    def new_chat(self, title: str = "New chat") -> str:
        i = uid(); now = time.time()
        self.db.x("INSERT INTO chats(id,title,created,updated) VALUES(?,?,?,?)", (i, title, now, now)); return i

    def add_message(self, chat_id: str, role: str, content: str, task_id: str | None = None, emit: bool = True) -> dict:
        m = {"id": uid(), "chat_id": chat_id, "role": role, "content": content, "ts": time.time(), "task_id": task_id}
        self.db.x("INSERT INTO messages(id,chat_id,role,content,ts,task_id) VALUES(?,?,?,?,?,?)", tuple(m.values()))
        self.db.x("UPDATE chats SET updated=? WHERE id=?", (m["ts"], chat_id))
        if emit: self.bus.emit("chat.message", m)
        return m

    def recent_messages(self, chat_id: str | None) -> list[dict]:
        if not chat_id: return []
        return list(reversed(self.db.q("SELECT role,content FROM messages WHERE chat_id=? ORDER BY ts DESC LIMIT 10", (chat_id,))))

    async def chat_turn(self, text: str, chat_id: str | None, emit_error: bool = True) -> dict:
        """One user message -> reply, control action, or a durable task. Shared by the legacy /chat and the Gen 1 /v1/chat routes."""
        if not chat_id or not self.db.one("SELECT 1 FROM chats WHERE id=?", (chat_id,)): chat_id = self.new_chat()
        history = self.recent_messages(chat_id)
        self.add_message(chat_id, "user", text)
        if len(history) == 0: self.db.x("UPDATE chats SET title=? WHERE id=?", (text[:40], chat_id))
        self._interpreting += 1; self.refresh_orb()
        try:
            active = self.db.q("SELECT id,goal,status FROM tasks WHERE status NOT IN ('completed','failed','cancelled') ORDER BY created DESC LIMIT 8")
            out = await self.planner.interpret(text, history=history, active=active, sub_ok=(self.sub.configured()[0] or self.primary.configured()[0]))
        except ProviderError as e:
            self.on_provider_problem(e)
            m = self.add_message(chat_id, "assistant", f"I couldn't reach the model ({e.kind}): {e}", emit=emit_error)
            return {"chat_id": chat_id, "kind": "error", "message": m, "provider_error": e}
        finally:
            self._interpreting -= 1; self.refresh_orb()
        self.runtime_issue = ""; self.refresh_orb()
        kind = out.get("kind")
        if kind == "plan":
            tid = await self.sched.submit(text, out, chat_id=chat_id)
            m = self.add_message(chat_id, "assistant", out.get("say") or "On it.", tid)
            return {"chat_id": chat_id, "kind": "task", "task_id": tid, "message": m}
        if kind == "control":
            act, tgt = out.get("action"), out.get("target")
            live = self.db.q("SELECT id FROM tasks WHERE status NOT IN ('completed','failed','cancelled') ORDER BY created DESC")
            ids = [tgt] if tgt and any(t["id"] == tgt for t in live) else [t["id"] for t in live[:1]] if act != "status" else []
            for i in ids:
                if act == "cancel": await self.sched.cancel(i)
                elif act == "pause": self.sched.pause(i, True)
                elif act == "resume": self.sched.pause(i, False)
            reply = out.get("text") or act
            if act == "status": reply += "\n" + ("\n".join(f"• {t['goal'][:60]} — {t['status']}" for t in self.db.q("SELECT goal,status FROM tasks WHERE status NOT IN ('completed','failed','cancelled')")) or "No active tasks.")
            return {"chat_id": chat_id, "kind": "control", "message": self.add_message(chat_id, "assistant", reply)}
        return {"chat_id": chat_id, "kind": "reply", "message": self.add_message(chat_id, "assistant", out.get("text") or "…")}

    # model/problem handling -----------------------------------------------------------------
    def on_provider_problem(self, e: ProviderError) -> None:
        self.runtime_issue = f"{e.kind}: {e}"; self.bus.emit("provider.health", {"ok": False, "error": self.runtime_issue}); self.refresh_orb()

    async def run_subagent(self, task_id, spec, run_tool): return await run_subagent(self, task_id, spec, lambda t, a: run_tool(t, a))

    async def extract_memory(self, task_id: str, goal: str, summary: str) -> None:
        ok, _ = self.primary.configured()
        if not ok or not self._settings.get("memory_automatic"): return      # Settings -> Memory -> Automatic memory
        try:
            out = await self.primary.chat_json([{"role": "system", "content": "Extract ONLY durable, useful, non-sensitive facts/preferences/reusable procedures from this finished task. Never include passwords, keys, tokens, cookies or personal data not needed later. Return JSON {\"memories\":[{\"text\":\"...\",\"kind\":\"semantic|preference|episodic|task_outcome\",\"provenance\":\"user-stated|observed|inferred\",\"confidence\":0.0-1.0}]} (empty list if none)."},
                                                {"role": "user", "content": f"Goal: {goal}\nOutcome: {summary[:1500]}"}], max_tokens=600)
            cats = set(self._settings.get("memory_categories") or [])
            legacy = {"fact": "semantic", "procedure": "semantic", "environment": "semantic"}
            for m in (out.get("memories") or [])[:5]:
                kind = legacy.get(m.get("kind"), m.get("kind"))
                if kind not in ("semantic", "preference", "episodic", "task_outcome"): kind = "semantic"
                if kind not in cats: continue                                    # category switched off in Settings
                self.memory.add(str(m.get("text", "")), kind, m.get("provenance", "inferred") if m.get("provenance") in ("user-stated", "observed", "inferred") else "inferred", float(m.get("confidence", 0.5)), task_id)
        except Exception:
            pass

    # orb state (derived from REAL backend facts only) -----------------------------------------
    def orb_state(self) -> dict:
        if self.stopping: return {"state": "stopping", "label": "STOPPING", "detail": ""}
        if self.starting: return {"state": "starting", "label": "STARTING", "detail": ""}
        if not self.active: return {"state": "standby", "label": "SYSTEM STANDBY", "detail": self.start_error}
        statuses = [r["status"] for r in self.db.q("SELECT status FROM tasks WHERE status IN ('planning','running','verifying','retry_wait')")]
        issue = self.runtime_issue or self.provider_issue or self.voice["error"]
        if issue: return {"state": "degraded", "label": "ISSUE / DEGRADED", "detail": issue}
        if "planning" in statuses or self._interpreting: return {"state": "thinking", "label": "THINKING", "detail": ""}
        if statuses: return {"state": "executing", "label": "EXECUTING", "detail": ""}
        if self.voice["speaking"]: return {"state": "speaking", "label": "SPEAKING", "detail": ""}
        if self.voice["muted"]: return {"state": "muted", "label": "MUTED", "detail": ""}
        if self.voice["mic"] == "ok": return {"state": "listening", "label": "LISTENING", "detail": ""}
        return {"state": "ready", "label": "READY (TEXT ONLY)", "detail": self.voice_note}

    _interpreting = 0

    def refresh_orb(self) -> None:
        o = self.orb_state()
        if o != self._orb: self._orb = o; self.bus.emit("orb.state", o)

    async def start(self) -> dict:
        if self.active or self.starting: return {"ok": self.active, "orb": self.orb_state()}
        self.starting = True; self.start_error = ""; self.refresh_orb()
        self.bus.emit("agent.lifecycle", {"phase": "starting"})
        try:
            self.registry_health = {t["id"]: t["available"] for t in self.registry.specs()}
            h1 = await self.primary.health(); self.bus.emit("provider.health", h1)
            if not h1["ok"]:
                self.start_error = f"Primary model not ready: {h1['error']}"; self.provider_issue = ""
                self.bus.emit("agent.lifecycle", {"phase": "failed", "error": self.start_error}); return {"ok": False, "error": self.start_error}
            sub_note = ""
            if self.settings()["sub_model"]:
                h2 = await self.sub.health(); self.bus.emit("provider.health", h2)
                if not h2["ok"]: sub_note = f"Sub-agent model not ready: {h2['error']}"
            self.provider_issue = sub_note
            self.voice.update(mic="off", error=""); self.voice_note = "Voice is off in Settings"
            await self.sched.recover(); self.sched.start_workers()
            self.active = True; await self._start_voice(); self.starting = False; self.refresh_orb()
            self.bus.emit("agent.lifecycle", {"phase": "active", "voice_enabled": self.settings()["voice_enabled"]})
            return {"ok": True, "orb": self.orb_state(), "voice_enabled": self.settings()["voice_enabled"]}
        except Exception as e:
            self.start_error = f"Startup failed: {type(e).__name__}: {e}"; self.bus.emit("agent.lifecycle", {"phase": "failed", "error": self.start_error})
            return {"ok": False, "error": self.start_error}
        finally:
            self.starting = False; self.refresh_orb()

    def _voice_hint(self, hint: str) -> None:
        v = self.voice
        if hint == "speaking": v.update(speaking=True)
        elif hint == "listening": v.update(speaking=False, error="" if v["error"].startswith("Voice") else v["error"], mic="ok")
        elif hint == "reconnecting": v.update(speaking=False, error="Voice session lost - reconnecting to Gemini Live...")
        elif hint == "error_voice": v.update(mic="error", speaking=False, error="Voice session lost and could not reconnect. Press STOP then START AI.")
        elif hint == "mic_lost": v.update(mic="error", error="Voice: microphone audio stopped arriving.")
        elif hint == "mic_recovered": v.update(mic="ok", error="")
        self.refresh_orb()

    async def _start_voice(self) -> None:
        """Gemini Live voice. Only claims LISTENING after real microphone frames arrive; a failure is reported, never hidden."""
        s = self._settings
        if not s["voice_enabled"]: self.voice_note = "Voice is off in Settings"; return
        if not get_secret("gemini_api_key") or not s["gemini_model"]: self.voice_note = "Text only - add a Gemini Live key and model in Settings > Providers for voice"; return
        from .gen1_api import settings_view
        from .voice_live import VoiceService as LiveVoice, VoiceError
        class Sec:
            def has(self, _p, _k): return bool(get_secret("gemini_api_key"))
            def get(self, _p, _k): return get_secret("gemini_api_key")
        live = LiveVoice(self.bus, lambda: settings_view(self), Sec(), self.voice_request, lambda: {"identity": self._settings["soul"]["identity"], "style": self._settings["soul"]["style"]})
        live.on_hint = self._voice_hint
        try:
            await live.start(); self.live = live; self.voice.update(mic="ok", error="")
        except VoiceError as e:
            self.live = None; self.voice.update(mic="error", error=f"Voice: {e}"); self.bus.emit("voice.start_failed", {"error": str(e), "code": e.code})
        except Exception as e:
            self.live = None; self.voice.update(mic="error", error=f"Voice: {type(e).__name__}: {e}"[:200])

    async def voice_request(self, text: str) -> str:
        """The Live model is only the voice: every request is answered by the agent. Returns the text Gemini must speak."""
        self.bus.emit("voice.transcript", {"role": "user", "text": text})
        r = await self.chat_turn(text, getattr(self, "_voice_chat", None), emit_error=False)
        self._voice_chat = r["chat_id"]
        if r["kind"] == "error": return f"I could not reach my reasoning model: {r['provider_error']}"
        if r["kind"] != "task": return r["message"]["content"]
        tid = r["task_id"]
        for _ in range(240):                                          # wait up to 2 minutes for the durable task to finish
            row = self.db.one("SELECT status, summary, error FROM tasks WHERE id=?", (tid,))
            if row and row["status"] in ("completed", "failed", "cancelled"):
                return (row["summary"] or "Done.") if row["status"] == "completed" else (row["error"] or f"The task {row['status']}.")
            await asyncio.sleep(0.5)
        return "That is still running. I will keep working and the result will appear in the chat."

    async def stop(self) -> dict:
        self.stopping = True; self.start_error = ""; self.refresh_orb()
        try:
            self.active = False
            if self.live:
                try: await self.live.stop()
                finally: self.live = None
            await self.sched.stop_workers()
            self.voice.update(mic="off", speaking=False, muted=False, error=""); self.provider_issue = ""; self.runtime_issue = ""
            self.bus.emit("agent.lifecycle", {"phase": "stopped"})
        finally:
            self.stopping = False; self.refresh_orb()
        return {"ok": True}

class _OrbWatcher(asyncio.Queue):
    """Recompute orb state whenever a task/agent/voice event passes through the bus."""
    def __init__(self, core): super().__init__(maxsize=10**9); self.core = core
    def put_nowait(self, ev):
        if ev["type"] not in ("orb.state", "voice.level", "voice.transcript") and ev["type"].split(".")[0] in ("task", "agent", "voice", "provider", "subagent"):
            self.core.refresh_orb()

def create_app() -> FastAPI:
    core = Core()
    token = os.environ.get("STONIC_TOKEN", "")
    h = logging.StreamHandler(); h.addFilter(RedactFilter()); logging.basicConfig(level=logging.INFO, handlers=[h], force=True)
    class Ring(logging.Handler):
        def emit(self, r): core.logs.append({"ts": time.time(), "level": r.levelname, "msg": redact(r.getMessage())})
    rh = Ring(); rh.addFilter(RedactFilter()); logging.getLogger().addHandler(rh)
    app = FastAPI(title="Stonic Agent", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.core = core

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if int(request.headers.get("content-length") or 0) > MAX_BODY: return JSONResponse({"error": "payload too large"}, 413)
        origin = request.headers.get("origin")
        if origin and not re.match(r"^(null|file://|app://.*|http://(localhost|127\.0\.0\.1)(:\d+)?)$", origin): return JSONResponse({"error": "origin not allowed"}, 403)
        resp = await call_next(request)
        if origin: resp.headers["Access-Control-Allow-Origin"] = origin; resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"; resp.headers["Access-Control-Allow-Methods"] = "GET,POST,PUT,DELETE,OPTIONS"
        return resp

    @app.options("/{p:path}")
    async def preflight(p: str): return Response(status_code=204)

    def auth(request: Request):
        got = (request.headers.get("x-stonic-token") or request.headers.get("authorization", "").removeprefix("Bearer ")).strip()
        if not token or not hmac.compare_digest(got, token): raise HTTPException(401, "unauthorized")

    A = [Depends(auth)]

    @app.get("/health", dependencies=A)
    async def health(): return {"ok": True, "version": __version__, "platform": os.sys.platform, "active": core.active}

    @app.get("/snapshot", dependencies=A)
    async def snapshot():
        chats = core.db.q("SELECT * FROM chats ORDER BY updated DESC LIMIT 30")
        if not chats: core.new_chat(); chats = core.db.q("SELECT * FROM chats ORDER BY updated DESC LIMIT 30")
        return {"orb": core.orb_state(), "active": core.active, "voice": core.voice, "tasks": core.db.q("SELECT * FROM tasks ORDER BY created DESC LIMIT 100"),
                "agents": core.db.q("SELECT * FROM agents ORDER BY created DESC LIMIT 50"), "chats": chats,
                "messages": core.db.q("SELECT * FROM messages WHERE chat_id=? ORDER BY ts", (chats[0]["id"],)), "settings": core.settings(),
                "secrets": secret_status(), "data_dir": str(core.data_dir), "health": {"primary": core.primary.last_health, "sub": core.sub.last_health},
                "capacity": {"tasks": core.settings()["max_concurrent_tasks"]}}

    @app.post("/start", dependencies=A)
    async def start(): return await core.start()

    @app.post("/stop", dependencies=A)
    async def stop(): return await core.stop()

    @app.post("/voice/state", dependencies=A)
    async def voice_state(b: dict):
        for k in ("mic", "muted", "speaking", "error"):
            if k in b: core.voice[k] = b[k] if k != "error" else str(b[k])[:200]
        core.bus.emit("voice.state", dict(core.voice)); core.refresh_orb(); return core.voice

    @app.post("/voice/transcribe", dependencies=A)
    async def transcribe(request: Request):
        s = core.settings()
        if not s["stt_base_url"] or not s["stt_model"]: raise HTTPException(409, "Speech-to-text is not configured (Settings → Voice).")
        audio = await request.body()
        if len(audio) < 800: return {"text": ""}
        key = get_secret("stt_api_key") or get_secret("provider_api_key")
        try:
            async with httpx.AsyncClient(timeout=60) as c:
                r = await c.post(s["stt_base_url"].rstrip("/") + "/audio/transcriptions", headers={"Authorization": f"Bearer {key}"},
                                 files={"file": ("speech.webm", audio, request.headers.get("content-type", "audio/webm"))}, data={"model": s["stt_model"]})
        except httpx.HTTPError as e: raise HTTPException(502, f"STT network error: {type(e).__name__}")
        if r.status_code >= 400: raise HTTPException(502, f"STT provider HTTP {r.status_code}")
        return {"text": (r.json().get("text") or "").strip()}

    @app.post("/chat", dependencies=A)
    async def chat(b: dict):
        text = str(b.get("text", "")).strip()[:8000]
        if not text: raise HTTPException(400, "empty")
        if not core.active: raise HTTPException(409, "Stonic is stopped. Press START AI first.")
        r = await core.chat_turn(text, b.get("chat_id"))
        out = {"chat_id": r["chat_id"], "kind": r["kind"]}
        if "task_id" in r: out["task_id"] = r["task_id"]
        if r["kind"] == "error": out["message"] = r["message"]
        return out

    @app.get("/tasks", dependencies=A)
    async def tasks(): return core.db.q("SELECT * FROM tasks ORDER BY created DESC LIMIT 200")

    @app.get("/tasks/{tid}", dependencies=A)
    async def task(tid: str):
        t = core.db.one("SELECT * FROM tasks WHERE id=?", (tid,))
        if not t: raise HTTPException(404)
        steps = core.db.q("SELECT step_id,goal,tool,status,evidence,attempt,started,ended FROM steps WHERE task_id=? AND status!='superseded' ORDER BY rowid", (tid,))
        for s in steps: s["evidence"] = {k: v for k, v in json.loads(s["evidence"] or "{}").items() if k != "_result"}
        return {**t, "steps": steps, "agents": core.db.q("SELECT * FROM agents WHERE task_id=?", (tid,))}

    @app.post("/tasks/{tid}/cancel", dependencies=A)
    async def cancel(tid: str): return {"cancelled": await core.sched.cancel(tid)}

    @app.post("/tasks/{tid}/pause", dependencies=A)
    async def pause(tid: str, b: dict): core.sched.pause(tid, bool(b.get("paused", True))); return {"ok": True}

    @app.post("/tasks/{tid}/confirm", dependencies=A)
    async def confirm(tid: str, b: dict): return {"ok": core.sched.confirm(tid, bool(b.get("approved")))}

    @app.get("/agents", dependencies=A)
    async def agents(): return core.db.q("SELECT * FROM agents ORDER BY created DESC LIMIT 100")

    @app.get("/skills", dependencies=A)
    async def skills():
        return {"tools": core.registry.specs(), "providers": {"primary": core.primary.last_health, "sub": core.sub.last_health, "primary_configured": core.primary.configured()[1] or "configured",
                "sub_configured": core.sub.configured()[1] or "configured", "stt": bool(core.settings()["stt_base_url"] and core.settings()["stt_model"]), "search": core.settings()["search_provider"]}}

    # memory
    @app.get("/memory", dependencies=A)
    async def mem_list(q: str = ""): return core.memory.search(q, 100)

    @app.post("/memory", dependencies=A)
    async def mem_add(b: dict):
        m = core.memory.add(str(b.get("text", "")), b.get("kind", "fact"), "user-stated", 1.0)
        if not m: raise HTTPException(400, "Empty text or it looks like a secret (secrets are never stored in memory).")
        return m

    @app.put("/memory/{mid}", dependencies=A)
    async def mem_upd(mid: str, b: dict):
        m = core.memory.update(mid, str(b.get("text", "")))
        if not m: raise HTTPException(400, "rejected")
        return m

    @app.delete("/memory/{mid}", dependencies=A)
    async def mem_del(mid: str): core.memory.delete(mid); return {"ok": True}

    # settings & secrets
    @app.put("/settings", dependencies=A)
    async def put_settings(b: dict):
        s = core.set_settings(b)
        if "max_concurrent_tasks" in b and core.active: core.sched.start_workers()
        core.memory.prune(int(s["retention_days"])); return s

    @app.put("/secrets/{name}", dependencies=A)
    async def put_secret(name: str, b: dict):
        if name not in SECRET_NAMES: raise HTTPException(404)
        where = set_secret(name, str(b.get("value", ""))); return {"stored_in": where, **secret_status()}

    @app.post("/provider/models", dependencies=A)
    async def list_models():
        try: return {"models": await core.primary.list_models()}
        except ProviderError as e: raise HTTPException(502, f"{e.kind}: {e}")
        except httpx.HTTPError as e: raise HTTPException(502, f"network: {type(e).__name__}")

    @app.post("/provider/test", dependencies=A)
    async def test_provider():
        r = {"primary": await core.primary.health()}
        if core.settings()["sub_model"]: r["sub"] = await core.sub.health()
        core.bus.emit("provider.health", r["primary"]); return r

    # chats, notes, logs, feeds
    @app.post("/chats", dependencies=A)
    async def chats_new(): return {"id": core.new_chat()}

    @app.get("/chats", dependencies=A)
    async def chats_list(): return core.db.q("SELECT * FROM chats ORDER BY updated DESC LIMIT 50")

    @app.get("/chats/{cid}/messages", dependencies=A)
    async def chat_msgs(cid: str): return core.db.q("SELECT * FROM messages WHERE chat_id=? ORDER BY ts", (cid,))

    @app.get("/notes", dependencies=A)
    async def notes(): return core.db.q("SELECT * FROM notes ORDER BY updated DESC")

    @app.post("/notes", dependencies=A)
    async def note_add(b: dict):
        i, now = uid(), time.time(); core.db.x("INSERT INTO notes(id,text,created,updated) VALUES(?,?,?,?)", (i, str(b.get("text", ""))[:5000], now, now)); return {"id": i}

    @app.put("/notes/{nid}", dependencies=A)
    async def note_upd(nid: str, b: dict): core.db.x("UPDATE notes SET text=?, updated=? WHERE id=?", (str(b.get("text", ""))[:5000], time.time(), nid)); return {"ok": True}

    @app.delete("/notes/{nid}", dependencies=A)
    async def note_del(nid: str): core.db.x("DELETE FROM notes WHERE id=?", (nid,)); return {"ok": True}

    @app.get("/logs", dependencies=A)
    async def logs(): return {"events": core.bus.history(200), "log": list(core.logs)[-200:]}

    _hl = {"t": 0.0, "items": []}
    @app.get("/headlines", dependencies=A)
    async def headlines():
        url = core.settings()["headlines_feed_url"]
        if not url: return {"configured": False, "items": []}
        if time.time() - _hl["t"] > 300:
            try:
                async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c: r = await c.get(url, headers={"User-Agent": "StonicAI"})
                root = ET.fromstring(r.content); items = []
                for it in list(root.iter("item")) + list(root.iter("{http://www.w3.org/2005/Atom}entry")):
                    title = (it.findtext("title") or it.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
                    link = it.findtext("link") or (it.find("{http://www.w3.org/2005/Atom}link").get("href") if it.find("{http://www.w3.org/2005/Atom}link") is not None else "")
                    if title: items.append({"title": title, "link": link, "published": it.findtext("pubDate") or it.findtext("{http://www.w3.org/2005/Atom}updated") or ""})
                _hl.update(t=time.time(), items=items[:12])
            except Exception as e: return {"configured": True, "items": [], "error": f"Feed unavailable: {type(e).__name__}"}
        return {"configured": True, "items": _hl["items"]}

    @app.websocket("/ws")
    async def ws(sock: WebSocket):
        got = sock.query_params.get("token", "")
        origin = sock.headers.get("origin")
        if not token or not hmac.compare_digest(got, token) or (origin and not re.match(r"^(null|file://|app://.*|http://(localhost|127\.0\.0\.1)(:\d+)?)$", origin)):
            await sock.close(code=4401); return
        await sock.accept(); q = core.bus.subscribe()
        try:
            await sock.send_json({"v": 1, "type": "hello", "orb": core.orb_state()})
            while True:
                ev = await q.get(); await sock.send_json(ev)
        except (WebSocketDisconnect, RuntimeError): pass
        finally: core.bus.unsubscribe(q)

    from .gen1_api import mount_gen1
    mount_gen1(app, core, auth, token)

    @app.on_event("startup")
    async def _startup():
        core.refresh_orb()
        if core.settings().get("start_agent_on_launch"): asyncio.create_task(core.start())   # opt-in only; off by default

    return app
