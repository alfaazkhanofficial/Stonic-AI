"""Gen 1 UI contract (`/v1/*` + `/v1/events`) served by the Stonic agent service.

The desktop shell and React UI speak this contract; the agent core (planner, durable scheduler, tools, memory, provider client) is the
Stonic AI backend. This module only TRANSLATES - it owns no task/agent truth. Everything it returns is read from, or written through,
the core, so the UI can never show a state the backend does not actually have."""
import asyncio
import base64
import hmac
import json
import os
import platform
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from . import __version__
from .config import SECRET_NAMES, get_secret, secret_status, set_secret
from .db import uid
from .models.provider import ProviderError
from .redact import redact

SECRETS = {"nemotron": "provider_api_key", "geminiLive": "gemini_api_key", "tavily": "search_api_key"}
STATE = {"standby": "STOPPED", "starting": "STARTING", "stopping": "STOPPING", "listening": "LISTENING", "muted": "LISTENING", "ready": "READY",
         "thinking": "THINKING", "executing": "EXECUTING", "speaking": "SPEAKING", "degraded": "DEGRADED"}
TERMINAL = ("completed", "failed", "cancelled")
LIVE_SQL = "('planning','running','verifying','retry_wait')"
MEMORY_TYPES = ("semantic", "preference", "episodic", "task_outcome")
PROVIDER_LINK = "settings/providers"

def iso(ts: float | None) -> str:
    return datetime.fromtimestamp(ts or 0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

class ApiErr(Exception):
    def __init__(self, status: int, code: str, message: str, hint: str | None = None, link: str | None = None):
        super().__init__(message); self.status, self.code, self.message, self.hint, self.link = status, code, message, hint, link

def err_body(e: ApiErr) -> dict:
    return {"error": {"code": e.code, "message": e.message, "hint": e.hint, "settings_link": e.link}}

# ------------------------------------------------------------------------------------------------ settings contract
def _bool(v):
    if not isinstance(v, bool): raise ValueError("must be on or off")
    return v
def _int(lo, hi):
    def f(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v: raise ValueError(f"must be a whole number from {lo} to {hi}")
        if not lo <= v <= hi: raise ValueError(f"must be from {lo} to {hi}")
        return int(v)
    return f
def _num(lo, hi):
    def f(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)): raise ValueError(f"must be a number from {lo} to {hi}")
        if not lo <= v <= hi: raise ValueError(f"must be from {lo} to {hi}")
        return float(v) if isinstance(v, float) else int(v)
    return f
def _str(n):
    def f(v):
        if not isinstance(v, str): raise ValueError("must be text")
        if len(v) > n: raise ValueError(f"must be at most {n} characters")
        return v.strip()
    return f
def _url(v):
    v = _str(500)(v)
    if v and not re.match(r"^https?://", v): raise ValueError("must start with http:// or https://")
    return v.rstrip("/")
def _enum(*vals):
    def f(v):
        if v not in vals: raise ValueError("must be one of: " + ", ".join(vals))
        return v
    return f
def _domains(v):
    if not isinstance(v, list) or len(v) > 50 or not all(isinstance(x, str) and 0 < len(x) <= 253 for x in v): raise ValueError("must be a list of domain names")
    return [x.strip() for x in v]
def _cats(v):
    if not isinstance(v, list) or not all(x in MEMORY_TYPES for x in v): raise ValueError("unknown memory category")
    return list(dict.fromkeys(v))
def _dev(v):
    return "" if v in (None, "") else _str(200)(v)
def _retention(v):
    return 0 if v is None else _int(1, 3650)(v)
def _shortcut(v):
    v = _str(80)(v)
    if not re.match(r"^[A-Za-z0-9+_ ]*$", v): raise ValueError("use Electron accelerator syntax, e.g. CommandOrControl+Alt+Shift+S")
    return v

FIELDS = {  # contract path -> (flat core setting, validator)
    "providers.nemotron.endpoint": ("provider_base_url", _url), "providers.nemotron.modelId": ("primary_model", _str(200)),
    "providers.nemotron.subModelId": ("sub_model", _str(200)), "providers.nemotron.timeoutSeconds": ("request_timeout_s", _num(5, 600)),
    "providers.tavily.searchDepth": ("tavily_search_depth", _enum("basic", "advanced")), "providers.tavily.maxResults": ("tavily_max_results", _int(1, 20)),
    "providers.tavily.includeDomains": ("tavily_include_domains", _domains), "providers.tavily.excludeDomains": ("tavily_exclude_domains", _domains),
    "providers.geminiLive.modelId": ("gemini_model", _str(200)), "providers.geminiLive.voice": ("gemini_voice", _str(60)),
    "providers.geminiLive.vadSensitivity": ("gemini_vad", _enum("low", "medium", "high")), "providers.geminiLive.allowInterruption": ("gemini_barge_in", _bool),
    "providers.geminiLive.inputDeviceId": ("audio_input_device", _dev), "providers.geminiLive.outputDeviceId": ("audio_output_device", _dev),
    "voice.enabled": ("voice_enabled", _bool),
    "memory.automatic": ("memory_automatic", _bool), "memory.retentionDays": ("retention_days", _retention), "memory.categories": ("memory_categories", _cats),
    "computerUse.enabled": ("computer_enabled", _bool), "computerUse.screenObservation": ("screen_observation", _bool),
    "computerUse.overlaysEnabled": ("overlays_enabled", _bool), "computerUse.activityPillEnabled": ("overlay_pill", _bool),
    "computerUse.screenOutlineEnabled": ("overlay_outline", _bool), "computerUse.customCursorEnabled": ("overlay_cursor", _bool),
    "computerUse.monitorIndex": ("monitor_index", _int(0, 15)), "computerUse.emergencyStopShortcut": ("emergency_stop_shortcut", _shortcut),
    "computerUse.confirmHighRisk": ("confirm_high_risk", _bool),
    "startup.launchAtLogin": ("launch_at_login", _bool), "startup.startAgentOnLaunch": ("start_agent_on_launch", _bool),
    "limits.maxConcurrentTasks": ("max_concurrent_tasks", _int(1, 8)), "limits.maxConcurrentSubagents": ("max_subagents", _int(1, 8)),
    "limits.maxReplans": ("max_replans", _int(0, 6)),
    "ui.reducedMotion": ("reduced_motion", _bool), "ui.autoConnectOnSend": ("auto_connect_on_send", _bool),
}

def settings_view(core) -> dict:
    s = core.settings()
    return {"schemaVersion": 1,
            "providers": {"nemotron": {"endpoint": s["provider_base_url"], "modelId": s["primary_model"], "subModelId": s["sub_model"], "timeoutSeconds": s["request_timeout_s"]},
                          "tavily": {"searchDepth": s["tavily_search_depth"], "maxResults": s["tavily_max_results"], "includeDomains": s["tavily_include_domains"], "excludeDomains": s["tavily_exclude_domains"]},
                          "geminiLive": {"modelId": s["gemini_model"], "voice": s["gemini_voice"], "vadSensitivity": s["gemini_vad"], "allowInterruption": s["gemini_barge_in"],
                                         "inputDeviceId": s["audio_input_device"] or None, "outputDeviceId": s["audio_output_device"] or None}},
            "voice": {"enabled": s["voice_enabled"]},
            "memory": {"automatic": s["memory_automatic"], "retentionDays": s["retention_days"] or None, "categories": s["memory_categories"]},
            "computerUse": {"enabled": s["computer_enabled"], "screenObservation": s["screen_observation"], "overlaysEnabled": s["overlays_enabled"],
                            "activityPillEnabled": s["overlay_pill"], "screenOutlineEnabled": s["overlay_outline"], "customCursorEnabled": s["overlay_cursor"],
                            "monitorIndex": s["monitor_index"], "emergencyStopShortcut": s["emergency_stop_shortcut"], "confirmHighRisk": s["confirm_high_risk"]},
            "startup": {"launchAtLogin": s["launch_at_login"], "startAgentOnLaunch": s["start_agent_on_launch"]},
            "limits": {"maxConcurrentTasks": s["max_concurrent_tasks"], "maxConcurrentSubagents": s["max_subagents"], "maxReplans": s["max_replans"]},
            "ui": {"reducedMotion": s["reduced_motion"], "autoConnectOnSend": s["auto_connect_on_send"]}}

def flatten_patch(patch: dict) -> dict:
    flat, errors = {}, []
    def walk(node, prefix):
        for k, v in node.items():
            path = f"{prefix}.{k}" if prefix else k
            if path in FIELDS:
                key, check = FIELDS[path]
                try: flat[key] = check(v)
                except ValueError as e: errors.append(f"{path} {e}")
            elif isinstance(v, dict): walk(v, path)
            else: errors.append(f"unknown setting '{path}'")
    walk(patch, "")
    if errors: raise ApiErr(422, "VALIDATION_FAILED", "; ".join(errors)[:400])
    return flat

def mask(v: str) -> str | None:
    return None if not v else ("••••" + v[-4:] if len(v) > 8 else "••••")

def secrets_view() -> dict:
    return {pid: {"set": bool(get_secret(name)), "masked": mask(get_secret(name))} for pid, name in SECRETS.items()}

def protection() -> str:
    b = secret_status()["backend"]
    return ("windows-credential-manager" if sys.platform == "win32" else "os-keyring") if b == "os_keyring" else "memory-only"

# ------------------------------------------------------------------------------------------------ agent state
def start_error(core, message: str) -> ApiErr:
    kind = (core.primary.last_health or {}).get("kind", "")
    table = {"not_configured": (409, "NOT_CONFIGURED"), "auth": (409, "PROVIDER_AUTH"), "unknown_model": (409, "UNKNOWN_MODEL"), "not_found": (409, "PROVIDER_NOT_FOUND"),
             "network": (502, "PROVIDER_UNREACHABLE"), "timeout": (502, "PROVIDER_UNREACHABLE"), "rate_limit": (429, "PROVIDER_RATE_LIMIT"), "server": (502, "PROVIDER_ERROR")}
    status, code = table.get(kind, (500, "START_FAILED"))
    return ApiErr(status, code, message, "Open Settings → Providers and use Test connection." if kind in table else None, PROVIDER_LINK if kind in table else None)

def snapshot(core) -> dict:
    o = core.orb_state(); st = STATE.get(o["state"], "STOPPED"); reason = o.get("detail") or None; error = None
    if st == "STOPPED" and core.start_error:
        e = start_error(core, core.start_error); st, reason, error = "ERROR", core.start_error, {"code": e.code, "message": e.message, "hint": e.hint, "settings_link": e.link}
    if o["state"] == "muted": reason = "Microphone muted"
    n = core.db.one(f"SELECT COUNT(*) c FROM tasks WHERE status IN {LIVE_SQL}")["c"]
    return {"state": st, "reason": reason, "error": error, "voice_active": core.voice["mic"] == "ok", "active_tasks": n,
            "can_start": st in ("STOPPED", "ERROR"), "can_stop": st not in ("STOPPED", "ERROR", "STOPPING")}

async def ensure_active(core) -> None:
    """Auto-connect on send: start the agent if it is stopped and the user allows it. Starting failures are reported truthfully."""
    if core.active: return
    for _ in range(240):                                   # another start already in flight: wait for it (<= 60 s)
        if not core.starting: break
        await asyncio.sleep(0.25)
    if core.active: return
    if not core.settings()["auto_connect_on_send"]:
        raise ApiErr(409, "AGENT_STOPPED", "STONIC is stopped.", "Press START AI, or turn on Auto-connect on send in Settings → Interface.", "settings/interface")
    r = await core.start()
    if not r.get("ok"): raise start_error(core, r.get("error") or "The agent could not start.")

# ------------------------------------------------------------------------------------------------ event translation
def translate(core, ev: dict, tx: dict) -> list[dict]:
    t, d = ev["type"], ev.get("data") or {}
    base = {"v": 1, "id": ev["id"], "timestamp": iso(ev["ts"]), "task_id": ev.get("task_id"), "agent_id": ev.get("agent_id")}
    mk = lambda type_, payload: {**base, "type": type_, "payload": payload}
    if t == "orb.state":
        snap = snapshot(core)
        if snap["state"] == tx["last"]: return []
        prev, tx["last"] = tx["last"], snap["state"]
        return [mk("agent.state_changed", {"from": prev, "to": snap["state"], "reason": snap["reason"], "error": snap["error"], "voice_active": snap["voice_active"]})]
    if t == "chat.message":
        if d.get("role") != "assistant": return []
        return [mk("chat.message_complete", {"conversation_id": d["chat_id"], "message_id": d["id"], "content": d["content"], "tools": [], "task_id": d.get("task_id")})]
    if t == "task.step.started": return [mk("task.step_started", {"title": d.get("goal"), "step": d.get("step"), "tool": d.get("tool")})]
    if t == "task.step.completed": return [mk("task.step_completed", d)]
    if t == "task.confirmation": return [mk("task.confirmation", {**d, "task_id": ev.get("task_id")})]
    if t.startswith("task."): return [mk(t, d)]
    if t.startswith("subagent."): return [mk("task.subagent_" + t.split(".", 1)[1], d)]
    if t == "provider.health": return [mk("provider.health_changed", {"provider": "nemotron", "ok": bool(d.get("ok")), "error": d.get("error")})]
    if t == "computer.action":
        label = f"{d.get('kind', 'working')} {d.get('target') or ''}".strip()
        return [mk("computer.action_started", {"label": label, "kind": d.get("kind"), "x": d.get("x"), "y": d.get("y")})]
    if t == "computer.control": return [mk("computer.control", {"active": bool(d.get("active"))})]
    if t == "visual.render": return [mk("visual.render", d)]
    if t.startswith("voice.") and t != "voice.state": return [mk(t, d)]
    if t == "memory.updated": return [mk("memory.changed", d)]
    if t == "settings.changed": return [mk("settings.changed", d)]
    return []

# ------------------------------------------------------------------------------------------------ views
STATUS_MAP = {"created": "QUEUED", "queued": "QUEUED", "planning": "RUNNING", "running": "RUNNING", "verifying": "RUNNING", "retry_wait": "RUNNING",
              "cancelling": "RUNNING", "completed": "COMPLETED", "failed": "FAILED", "cancelled": "CANCELLED"}

def task_view(core, r: dict, prog: dict | None = None) -> dict:
    st = STATUS_MAP.get(r["status"], r["status"].upper())
    if r["status"] == "failed" and r.get("outcome") == "partial": st = "PARTIAL"
    if r["id"] in core.sched.user_paused and st in ("QUEUED", "RUNNING"): st = "PAUSED"
    p = prog or {"total": r.get("progress_total") or 0, "completed": r.get("progress_done") or 0, "unverified": 0}
    return {"id": r["id"], "goal": r["goal"], "status": st, "outcome": r.get("outcome"), "summary": r.get("summary"), "current_op": r.get("current_op"),
            "progress": {"completed": p["completed"], "total": p["total"], "verified": max(0, p["completed"] - p["unverified"])},
            "parent_task_id": r.get("parent_id"), "error_summary": r.get("error"), "replans": r.get("replans") or 0,
            "created_at": iso(r["created"]), "updated_at": iso(r["updated"])}

def progress_map(core, ids: list[str]) -> dict:
    if not ids: return {}
    q = ",".join("?" * len(ids))
    rows = core.db.q(f"""SELECT task_id, COUNT(*) total, SUM(status='completed') completed,
        SUM(status='completed' AND (evidence LIKE '%"verified": false%' OR evidence LIKE '%"state_change_verified": false%')) unverified
        FROM steps WHERE status!='superseded' AND task_id IN ({q}) GROUP BY task_id""", ids)
    return {r["task_id"]: {"total": r["total"], "completed": r["completed"] or 0, "unverified": r["unverified"] or 0} for r in rows}

def memory_view(m: dict) -> dict:
    kind = m.get("kind") or "semantic"
    kind = {"fact": "semantic", "procedure": "semantic", "environment": "semantic"}.get(kind, kind)
    return {"id": m["id"], "content": m["text"], "memory_type": kind, "importance": m.get("confidence") or 0, "source_type": m.get("provenance"),
            "sensitivity_class": "none", "created_at": iso(m.get("created")), "updated_at": iso(m.get("updated"))}

VECTOR = {"available": False, "indexed": 0, "model": None, "reason": "this backend searches memories by keyword (SQLite FTS5); no embedding model is configured."}

def log_rows(core) -> list[dict]:
    rows = [{"ts": iso(r["ts"]), "_t": r["ts"], "level": r["level"], "component": "agent", "msg": r["msg"]} for r in core.logs]
    for e in core.bus.recent:
        if e["type"] in ("orb.state", "voice.state"): continue
        rows.append({"ts": iso(e["ts"]), "_t": e["ts"], "level": "ERROR" if e["type"].endswith(("failed", "validation_failed")) else "INFO", "component": e["type"].split(".")[0],
                     "msg": e["type"] + ((" " + json.dumps(e["data"], default=str)[:160]) if e.get("data") else ""), "details": {"task_id": e.get("task_id")} if e.get("task_id") else None})
    rows.sort(key=lambda r: r["_t"], reverse=True)
    return rows

def diagnostics(core) -> dict:
    return redact_obj_safe({"app": {"version": __version__, "python": platform.python_version(), "platform": platform.platform()}, "agent": snapshot(core),
                            "settings": settings_view(core), "secrets_set": {k: v["set"] for k, v in secrets_view().items()},
                            "tools": [{"id": t["id"], "available": t["available"], "reason": t["unavailable_reason"]} for t in core.registry.specs()],
                            "provider": {"primary": core.primary.last_health, "sub": core.sub.last_health},
                            "tasks": core.db.q("SELECT status, COUNT(*) n FROM tasks GROUP BY status"),
                            "recent_events": [{"ts": iso(e["ts"]), "type": e["type"], "task_id": e.get("task_id")} for e in list(core.bus.recent)[-80:]],
                            "recent_logs": [{"ts": r["ts"], "level": r["level"], "msg": r["msg"]} for r in log_rows(core)[:80]]})

def redact_obj_safe(o):
    return json.loads(redact(json.dumps(o, default=str)))

# ------------------------------------------------------------------------------------------------ the router
def mount_gen1(app, core, auth, token: str) -> None:
    r = APIRouter(); A = [Depends(auth)]
    started = time.time(); hl = {"t": 0.0, "data": None}; net = {"t": time.time(), "io": None}

    @app.exception_handler(ApiErr)
    async def _api_err(request: Request, e: ApiErr): return JSONResponse(err_body(e), e.status)

    # ---- settings / secrets -----------------------------------------------------------------------
    @r.get("/v1/settings", dependencies=A)
    async def get_settings():
        return {"settings": settings_view(core), "secrets": secrets_view(), "data_root": str(core.data_dir), "secret_protection": protection()}

    @r.put("/v1/settings", dependencies=A)
    async def put_settings(b: dict):
        flat = flatten_patch(b)
        if flat:
            core.set_settings(flat)
            if "retention_days" in flat: core.memory.prune(int(flat["retention_days"]))
            core.bus.emit("settings.changed", {"keys": sorted(flat)})
        return {"settings": settings_view(core)}

    @r.put("/v1/secrets/{provider}", dependencies=A)
    async def put_secret(provider: str, b: dict):
        if provider not in SECRETS: raise ApiErr(404, "NOT_FOUND", "Unknown provider.")
        v = str(b.get("value", "")).strip()
        if not v: raise ApiErr(422, "VALIDATION_FAILED", "The key is empty.")
        where = set_secret(SECRETS[provider], v)
        if provider == "tavily": core.set_settings({"search_provider": "tavily"})
        core.provider_state.pop(provider, None); core.bus.emit("settings.changed", {"secret": provider})
        return {"masked": mask(v), "stored_in": where}

    @r.delete("/v1/secrets/{provider}", dependencies=A)
    async def del_secret(provider: str):
        if provider not in SECRETS: raise ApiErr(404, "NOT_FOUND", "Unknown provider.")
        set_secret(SECRETS[provider], "")
        if provider == "tavily": core.set_settings({"search_provider": "duckduckgo"})
        core.provider_state.pop(provider, None); core.bus.emit("settings.changed", {"secret": provider})
        return {"deleted": True}

    @r.get("/v1/soul", dependencies=A)
    async def get_soul():
        s = core.settings()["soul"]
        return {"name": s["name"], "identity": s["identity"], "style": s["style"], "principles": [x for x in s["principles"].splitlines() if x.strip()]}

    @r.put("/v1/soul", dependencies=A)
    async def put_soul(b: dict):
        for k, n in (("name", 80), ("identity", 1500), ("style", 800)):
            if not isinstance(b.get(k), str) or not b[k].strip() or len(b[k]) > n: raise ApiErr(422, "VALIDATION_FAILED", f"{k} must be 1-{n} characters")
        pr = b.get("principles")
        if not isinstance(pr, list) or not all(isinstance(x, str) for x in pr) or len(pr) > 30: raise ApiErr(422, "VALIDATION_FAILED", "principles must be a list of up to 30 lines")
        core.set_settings({"soul": {"name": b["name"].strip(), "identity": b["identity"].strip(), "style": b["style"].strip(), "principles": "\n".join(x.strip() for x in pr if x.strip())}})
        core.bus.emit("settings.changed", {"keys": ["soul"]})
        return await get_soul()

    # ---- agent lifecycle -----------------------------------------------------------------------------
    @r.get("/v1/agent/state", dependencies=A)
    async def agent_state(): return snapshot(core)

    @r.post("/v1/agent/start", dependencies=A)
    async def agent_start():
        if core.active or core.starting: return snapshot(core)
        res = await core.start()
        if not res.get("ok"): raise start_error(core, res.get("error") or "The agent could not start.")
        return snapshot(core)

    @r.post("/v1/agent/stop", dependencies=A)
    async def agent_stop():
        await core.stop(); return snapshot(core)

    # ---- chat / conversations ------------------------------------------------------------------------
    @r.post("/v1/chat", dependencies=A)
    async def chat(b: dict):
        text = str(b.get("text", "")).strip()[:8000]
        if not text: raise ApiErr(422, "VALIDATION_FAILED", "The message is empty.")
        await ensure_active(core)
        res = await core.chat_turn(text, b.get("conversation_id"), emit_error=False)
        if res["kind"] == "error":
            e: ProviderError = res["provider_error"]; link = PROVIDER_LINK if e.kind in ("auth", "not_found", "not_configured") else None
            raise ApiErr(502, "PROVIDER_" + e.kind.upper(), f"The model could not be reached ({e.kind}): {e}", "Open Settings → Providers and use Test connection." if link else None, link)
        m = res["message"]
        return {"conversation_id": res["chat_id"], "message_id": m["id"], "content": m["content"], "tools": [], "kind": res["kind"], "task_id": res.get("task_id")}

    @r.get("/v1/conversations", dependencies=A)
    async def conversations():
        rows = core.db.q("SELECT c.id, c.title, c.created, c.updated FROM chats c WHERE EXISTS(SELECT 1 FROM messages m WHERE m.chat_id=c.id) ORDER BY c.updated DESC LIMIT 100")
        return {"conversations": [{"id": c["id"], "title": c["title"], "created_at": iso(c["created"]), "updated_at": iso(c["updated"])} for c in rows]}

    @r.get("/v1/conversations/{cid}/messages", dependencies=A)
    async def conv_messages(cid: str):
        if not core.db.one("SELECT 1 FROM chats WHERE id=?", (cid,)): raise ApiErr(404, "NOT_FOUND", "Conversation not found.")
        return {"messages": [{"id": m["id"], "role": m["role"], "content": m["content"], "created_at": iso(m["ts"])} for m in core.db.q("SELECT * FROM messages WHERE chat_id=? ORDER BY ts", (cid,))]}

    @r.delete("/v1/conversations/{cid}", dependencies=A)
    async def conv_delete(cid: str):
        core.db.x("DELETE FROM messages WHERE chat_id=?", (cid,)); core.db.x("DELETE FROM chats WHERE id=?", (cid,)); return {"deleted": True}

    # ---- tasks / sub-agents --------------------------------------------------------------------------
    @r.get("/v1/tasks", dependencies=A)
    async def tasks(limit: int = 60):
        rows = core.db.q("SELECT * FROM tasks ORDER BY created DESC LIMIT ?", (max(1, min(500, limit)),)); pm = progress_map(core, [t["id"] for t in rows])
        return {"tasks": [task_view(core, t, pm.get(t["id"])) for t in rows]}

    @r.post("/v1/tasks", dependencies=A)
    async def task_create(b: dict):
        goal = str(b.get("goal", "")).strip()[:8000]
        if not goal: raise ApiErr(422, "VALIDATION_FAILED", "The task goal is empty.")
        await ensure_active(core)
        tid = await core.sched.submit(goal, None)
        return task_view(core, core.db.one("SELECT * FROM tasks WHERE id=?", (tid,)))

    def _task(tid: str) -> dict:
        t = core.db.one("SELECT * FROM tasks WHERE id=?", (tid,))
        if not t: raise ApiErr(404, "NOT_FOUND", "Task not found.")
        return t

    @r.get("/v1/tasks/{tid}", dependencies=A)
    async def task_detail(tid: str):
        t = _task(tid); steps = []
        for s in core.db.q("SELECT * FROM steps WHERE task_id=? AND status!='superseded' ORDER BY rowid", (tid,)):
            ev = json.loads(s["evidence"] or "{}"); detail = ev.get("error") if s["status"] == "failed" else ", ".join(f"{k}={v}" for k, v in ev.items() if k not in ("summary", "error", "_result"))[:160]
            steps.append({"id": s["step_id"], "status": s["status"].upper(), "title": s["goal"], "tool_id": s["tool"], "verification": {"detail": detail or None}, "output_summary": (ev.get("summary") or ev.get("error") or "")[:400]})
        events = [{"id": e["id"], "created_at": iso(e["ts"]), "event_type": e["type"]} for e in core.db.q("SELECT id,ts,type FROM events WHERE task_id=? ORDER BY ts DESC LIMIT 60", (tid,))]
        return {**task_view(core, t, progress_map(core, [tid]).get(tid)), "steps": steps, "events": events}

    @r.post("/v1/tasks/{tid}/pause", dependencies=A)
    async def task_pause(tid: str):
        t = _task(tid)
        if t["status"] in TERMINAL: raise ApiErr(409, "INVALID_STATE", "The task has already finished.")
        core.sched.pause(tid, True); return task_view(core, _task(tid))

    @r.post("/v1/tasks/{tid}/resume", dependencies=A)
    async def task_resume(tid: str, redo_uncertain: bool = False):
        t = _task(tid)
        if t["status"] in TERMINAL: raise ApiErr(409, "INVALID_STATE", "The task has already finished.")
        core.sched.pause(tid, False); return task_view(core, _task(tid))

    @r.post("/v1/tasks/{tid}/cancel", dependencies=A)
    async def task_cancel(tid: str):
        _task(tid); await core.sched.cancel(tid); return task_view(core, _task(tid))

    @r.post("/v1/tasks/{tid}/confirm", dependencies=A)
    async def task_confirm(tid: str, b: dict):
        _task(tid)
        if not core.sched.confirm(tid, bool(b.get("approved"))): raise ApiErr(409, "INVALID_STATE", "This task is not waiting for a confirmation.")
        return {"ok": True}

    @r.get("/v1/subagents", dependencies=A)
    async def subagents():
        rows = core.db.q("SELECT * FROM agents WHERE status NOT IN ('completed','failed','cancelled') ORDER BY created DESC LIMIT 20")
        return {"agents": [{"id": a["id"], "task_id": a["task_id"], "role": a["role"], "goal": a["objective"] or a["role"] or "sub-agent", "status": (a["status"] or "running").upper(),
                            "progress": {"completed": a["progress_done"] or 0, "total": max(a["progress_done"] or 0, 1)} if a["progress_done"] else None} for a in rows]}

    # ---- memory --------------------------------------------------------------------------------------
    @r.get("/v1/memory", dependencies=A)
    async def memory_list(limit: int = 300, q: str = ""):
        rows = core.memory.search(q, max(1, min(1000, limit)))
        return {"items": [memory_view(m) for m in rows], "total": core.db.one("SELECT COUNT(*) c FROM memories")["c"], "vector": VECTOR}

    @r.post("/v1/memory/search", dependencies=A)
    async def memory_search(b: dict):
        return {"results": [memory_view(m) for m in core.memory.search(str(b.get("query", "")), max(1, min(100, int(b.get("limit", 20)))))]}

    @r.post("/v1/memory", dependencies=A)
    async def memory_add(b: dict):
        text, typ = str(b.get("content", "")).strip(), b.get("type", "semantic")
        if typ not in MEMORY_TYPES: raise ApiErr(422, "VALIDATION_FAILED", "Unknown memory type.")
        m = core.memory.add(text, typ, "user-stated", 1.0)
        if not m: raise ApiErr(422, "VALIDATION_FAILED", "Nothing was saved: the text is empty or looks like a secret (secrets are never stored in memory).")
        return memory_view(m)

    @r.patch("/v1/memory/{mid}", dependencies=A)
    async def memory_patch(mid: str, b: dict):
        if not core.memory.get(mid): raise ApiErr(404, "NOT_FOUND", "Memory not found.")
        m = core.memory.update(mid, str(b.get("content", "")).strip())
        if not m or not m["text"].strip(): raise ApiErr(422, "VALIDATION_FAILED", "The edit was rejected (empty or it looks like a secret).")
        return memory_view(m)

    @r.delete("/v1/memory/{mid}", dependencies=A)
    async def memory_delete(mid: str):
        core.memory.delete(mid); return {"deleted": True}

    @r.post("/v1/memory/clear", dependencies=A)
    async def memory_clear(confirm: bool = False):
        if not confirm: raise ApiErr(400, "CONFIRMATION_REQUIRED", "Pass confirm=true to delete every memory.")
        n = core.db.one("SELECT COUNT(*) c FROM memories")["c"]
        core.db.x("DELETE FROM memories"); core.db.x("DELETE FROM memories_fts"); core.bus.emit("memory.updated", {"op": "clear"})
        return {"deleted": n}

    @r.post("/v1/memory/reindex", dependencies=A)
    async def memory_reindex():
        rows = core.db.q("SELECT id,text FROM memories"); core.db.x("DELETE FROM memories_fts")
        for m in rows: core.db.x("INSERT INTO memories_fts(text,id) VALUES(?,?)", (m["text"], m["id"]))
        return {"indexed": len(rows), "total": len(rows)}

    @r.get("/v1/memory/export", dependencies=A)
    async def memory_export():
        return {"exported_at": iso(time.time()), "items": [memory_view(m) for m in core.memory.search("", 100000)]}

    # ---- notes ---------------------------------------------------------------------------------------
    @r.get("/v1/notes", dependencies=A)
    async def notes():
        return {"notes": [{"id": n["id"], "body": n["text"], "updated_at": iso(n["updated"]), "created_at": iso(n["created"])} for n in core.db.q("SELECT * FROM notes ORDER BY updated DESC")]}

    @r.post("/v1/notes", dependencies=A)
    async def note_add(b: dict):
        body = str(b.get("body", "")).strip()[:5000]
        if not body: raise ApiErr(422, "VALIDATION_FAILED", "The note is empty.")
        i, now = uid(), time.time(); core.db.x("INSERT INTO notes(id,text,created,updated) VALUES(?,?,?,?)", (i, body, now, now)); return {"id": i}

    @r.put("/v1/notes/{nid}", dependencies=A)
    async def note_put(nid: str, b: dict):
        core.db.x("UPDATE notes SET text=?, updated=? WHERE id=?", (str(b.get("body", ""))[:5000], time.time(), nid)); return {"ok": True}

    @r.delete("/v1/notes/{nid}", dependencies=A)
    async def note_del(nid: str):
        core.db.x("DELETE FROM notes WHERE id=?", (nid,)); return {"deleted": True}

    # ---- tools / skills ------------------------------------------------------------------------------
    @r.get("/v1/tools", dependencies=A)
    async def tools():
        return {"tools": [{"id": t["id"], "version": t["version"], "purpose": t["purpose"], "available": t["available"], "unavailable_reason": t["unavailable_reason"],
                           "trust": "skill" if t["id"].startswith("skill.") else "built-in", "irreversible": t["risk"] == "high"} for t in core.registry.specs()]}

    @r.get("/v1/skills", dependencies=A)
    async def skills(): return {"skills": core.skills.list()}

    @r.post("/v1/skills", dependencies=A)
    async def skill_add(b: dict):
        if not isinstance(b.get("manifest"), dict): raise ApiErr(422, "VALIDATION_FAILED", "manifest must be an object")
        return await core.skills.submit(b["manifest"], b.get("files") or {}, "installed")

    @r.post("/v1/skills/{sid}/enable", dependencies=A)
    async def skill_enable(sid: str, enabled: bool = True):
        try: core.skills.set_enabled(sid, enabled)
        except KeyError: raise ApiErr(404, "NOT_FOUND", "Unknown skill.")
        except PermissionError as e: raise ApiErr(409, "SKILL_NOT_VALIDATED", str(e))
        return {"id": sid, "enabled": enabled}

    @r.delete("/v1/skills/{sid}", dependencies=A)
    async def skill_del(sid: str):
        core.skills.remove(sid); return {"deleted": True}

    # ---- visual hub / headlines / screenshot ---------------------------------------------------------
    @r.get("/v1/visual/latest", dependencies=A)
    async def visual(): return {"visual": core.visual}

    async def tavily_search(query: str, n: int, topic: str = "general") -> dict:
        s = core.settings(); key = get_secret("search_api_key")
        if not key: raise ApiErr(409, "NOT_CONFIGURED", "Tavily API key is not set.", "Open Settings → Providers → Tavily.", PROVIDER_LINK)
        body = {"query": query, "max_results": n, "topic": topic, "search_depth": s["tavily_search_depth"]}
        if s["tavily_include_domains"]: body["include_domains"] = s["tavily_include_domains"]
        if s["tavily_exclude_domains"]: body["exclude_domains"] = s["tavily_exclude_domains"]
        try:
            async with httpx.AsyncClient(timeout=30) as c: resp = await c.post("https://api.tavily.com/search", json=body, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as e: raise ApiErr(502, "PROVIDER_UNREACHABLE", f"Tavily could not be reached ({type(e).__name__}).")
        if resp.status_code in (401, 403): raise ApiErr(409, "PROVIDER_AUTH", f"Tavily rejected the API key (HTTP {resp.status_code}).", "Check the key in Settings → Providers.", PROVIDER_LINK)
        if resp.status_code >= 400: raise ApiErr(502, "PROVIDER_ERROR", f"Tavily returned HTTP {resp.status_code}.")
        return resp.json()

    @r.get("/v1/headlines", dependencies=A)
    async def headlines(refresh: bool = False):
        if not get_secret("search_api_key"): return {"configured": False, "reason": "Tavily API key is not set.", "settings_link": PROVIDER_LINK, "items": []}
        if not refresh and hl["data"] and time.time() - hl["t"] < 900: return hl["data"]
        d = await tavily_search("top world news headlines today", 8, "news")
        hl.update(t=time.time(), data={"configured": True, "retrieved_at": iso(time.time()), "items": [{"title": x.get("title") or x.get("url"), "url": x.get("url")} for x in d.get("results", []) if x.get("url")]})
        return hl["data"]

    @r.post("/v1/computer/screenshot", dependencies=A)
    async def screenshot():
        s = core.settings()
        if not s["computer_enabled"] or not s["screen_observation"]:
            raise ApiErr(403, "NOT_AVAILABLE", "Screen observation is off.", "Turn on PC control and Screen observation first.", "settings/pc-control")
        tool = core.registry.get("screen.capture"); ok, why = tool.check()
        if not ok: raise ApiErr(409, "CAPTURE_FAILED", f"Screen capture is unavailable: {why}")
        res = await core.registry.run(tool, {"display": int(s["monitor_index"]) + 1}, {"emit": lambda t, d: core.bus.emit(t, d), "settings": core.settings, "data_dir": core.data_dir, "task_id": None})
        if not res.get("ok"): raise ApiErr(500, "CAPTURE_FAILED", res.get("error") or "Capture failed.")
        path = Path(res["evidence"]["path"])
        try: data = base64.b64encode(path.read_bytes()).decode()
        finally: path.unlink(missing_ok=True)                    # screenshots taken for the preview are not kept on disk
        return {"image_b64": data, "width": res["evidence"].get("width"), "height": res["evidence"].get("height")}

    # ---- providers: real connection tests ------------------------------------------------------------
    def remember(pid: str, ok: bool, ms: int, error: str | None = None):
        core.provider_state[pid] = {"status": "healthy" if ok else "failing", "latency_ms": ms, "error": error, "checked": iso(time.time())}

    @r.post("/v1/providers/{pid}/test", dependencies=A)
    async def provider_test(pid: str):
        t0 = time.monotonic(); ms = lambda: int((time.monotonic() - t0) * 1000)
        if pid == "nemotron":
            h = await core.primary.health(); live, models_error = None, None
            if get_secret("provider_api_key") and core.settings()["provider_base_url"]:
                try: live = await core.primary.list_models()
                except ProviderError as e: models_error = f"{e.kind}: {e}"
                except httpx.HTTPError as e: models_error = f"network: {type(e).__name__}"
            ok, err = bool(h.get("ok")), h.get("error")
            detail = f"Model '{h.get('model')}' is available."
            if ok and core.settings()["sub_model"]:
                h2 = await core.sub.health()
                if h2.get("ok"): detail += f" Sub-agent model '{h2.get('model')}' is available."
                else: ok, err = False, "Sub-agent model: " + str(h2.get("error"))
            remember(pid, ok, ms(), err); core.bus.emit("provider.health", {"ok": ok, "error": err})
            return {"ok": ok, "latency_ms": ms(), "detail": detail if ok else None, "error": None if ok else err, "live_models": live, "models_error": models_error}
        if pid == "tavily":
            try: d = await tavily_search("test", 1)
            except ApiErr as e: remember(pid, False, ms(), e.message); return {"ok": False, "error": e.message}
            remember(pid, True, ms()); return {"ok": True, "latency_ms": ms(), "detail": f"Search returned {len(d.get('results', []))} result(s)."}
        if pid == "geminiLive":
            from .models.gemini_models import list_live_models
            from .voice_live import GeminiLiveSession
            key = get_secret("gemini_api_key")
            if not key: return {"ok": False, "code": "PROVIDER_NOT_CONFIGURED", "error": "Gemini Live API key is not set."}
            try:
                models = await list_live_models(key)
            except Exception as e:
                # A model-list/network/runtime failure must not escape as an opaque HTTP 500.
                detail = f"Could not query Gemini Live models ({type(e).__name__}). Check network access and backend logs."
                remember(pid, False, ms(), detail)
                return {"ok": False, "code": "PROVIDER_TEST_FAILED", "error": detail,
                        "live_models": [], "models_error": detail}
            extra = {"live_models": models["models"], "models_error": models["error"]}
            if models["error"] and models["status"] in (400, 401, 403): remember(pid, False, ms(), models["error"]); return {"ok": False, "code": "PROVIDER_AUTH", "error": models["error"], **extra}
            chosen = core.settings()["gemini_model"]
            if not chosen: return {"ok": False, "code": "PROVIDER_NOT_CONFIGURED", "error": "Gemini Live model ID is not set." + (" Pick one of the models below." if models["models"] else ""), **extra}
            if models["ok"] and chosen not in models["models"]:
                return {"ok": False, "code": "MODEL_NOT_AVAILABLE", "error": f"'{chosen}' is not a Live model available to your key." + (" Choose one below." if models["models"] else " Your key lists no Live-capable models."), **extra}
            g, sess = core.settings(), None
            try:
                sess = GeminiLiveSession(key, chosen, g["gemini_voice"], g["gemini_vad"], "test"); await asyncio.wait_for(sess.connect(), 120)
                remember(pid, True, ms()); return {"ok": True, "latency_ms": ms(), "detail": "Live session opened and closed.", **extra}
            except Exception as e:
                remember(pid, False, ms(), str(e)[:200]); return {"ok": False, "code": getattr(e, "code", "PROVIDER_ERROR"), "error": str(e)[:300], **extra}
            finally:
                if sess:
                    try: await sess.close()
                    except Exception: pass
        raise ApiErr(404, "NOT_FOUND", "Unknown provider.")

    # ---- audio devices ---------------------------------------------------------------------------------
    @r.get("/v1/audio/devices", dependencies=A)
    async def audio_devices():
        from .voice_live import list_audio_devices
        return await asyncio.to_thread(list_audio_devices)

    # ---- status / logs / diagnostics -----------------------------------------------------------------
    @r.get("/v1/status", dependencies=A)
    async def status():
        import psutil
        now = time.time(); n = psutil.net_io_counters(); prev = net["io"] or n; dt = max(0.001, now - net["t"]); net.update(t=now, io=n)
        vm, du = psutil.virtual_memory(), shutil.disk_usage(core.data_dir)
        def prov(pid, configured, why, health=None):
            st = core.provider_state.get(pid)
            status = "unconfigured" if not configured else (health or (st["status"] if st else "untested"))
            return {"configured": configured, "reason": None if configured else why, "status": status, "latency_ms": (st or {}).get("latency_ms"), "error": (st or {}).get("error"), "last_checked_at": (st or {}).get("checked")}
        ph, ok_cfg = core.primary.last_health or {}, core.primary.configured()
        nem_health = "healthy" if ph.get("ok") else ("failing" if ph.get("kind") not in (None, "not_configured") else None)
        s = core.settings()
        proc = psutil.Process(os.getpid())
        queued = core.db.one("SELECT COUNT(*) c FROM tasks WHERE status='queued'")["c"]
        return {"timestamp": iso(now), "app": {"version": __version__, "uptime_s": int(now - started), "pid": os.getpid(), "agent_rss_mb": round(proc.memory_info().rss / 1048576, 1), "python": platform.python_version(), "platform": platform.platform()},
                "cpu": {"percent": psutil.cpu_percent(None), "cores": psutil.cpu_count()}, "memory": {"percent": vm.percent, "used_gb": round(vm.used / 1e9, 2), "total_gb": round(vm.total / 1e9, 2)},
                "disk": {"free_gb": round(du.free / 1e9, 1), "total_gb": round(du.total / 1e9, 1), "data_root": str(core.data_dir)},
                "network": {"down_kbps": round((n.bytes_recv - prev.bytes_recv) / dt / 1024, 1), "up_kbps": round((n.bytes_sent - prev.bytes_sent) / dt / 1024, 1)},
                "providers": {"nemotron": prov("nemotron", ok_cfg[0], ok_cfg[1], nem_health), "tavily": prov("tavily", bool(get_secret("search_api_key")), "Tavily API key is not set."),
                              "geminiLive": prov("geminiLive", bool(get_secret("gemini_api_key") and s["gemini_model"]), "Gemini Live key or model is not set.")},
                "audio": {"voice_active": core.voice["mic"] == "ok", "frames_received": core.live.frames if core.live else 0, "last_frame_age_s": round(time.monotonic() - core.live.last_frame, 1) if core.live and core.live.last_frame else None, "input_level": round(core.live.level, 2) if core.live else 0.0, "speaking": core.voice["speaking"], "voice_enabled": s["voice_enabled"], "error": core.voice["error"] or None},
                "agent": snapshot(core), "workers": {"active_tasks": core.db.one(f"SELECT COUNT(*) c FROM tasks WHERE status IN {LIVE_SQL}")["c"], "queued": queued, "subagents": core.db.one("SELECT COUNT(*) c FROM agents WHERE status NOT IN ('completed','failed','cancelled')")["c"]},
                "tools": {"registered": len(core.registry.tools), "available": sum(1 for t in core.registry.specs() if t["available"])},
                "memory_store": {"items": core.db.one("SELECT COUNT(*) c FROM memories")["c"], "vectors": VECTOR}, "secret_protection": protection()}

    @r.get("/v1/logs", dependencies=A)
    async def logs(q: str = "", level: str | None = None, limit: int = 300):
        rows, ql = log_rows(core), q.strip().lower()
        if level: rows = [x for x in rows if x["level"] == level.upper()]
        if ql: rows = [x for x in rows if ql in x["msg"].lower() or ql in x["component"].lower()]
        return {"logs": [{k: v for k, v in x.items() if k != "_t"} for x in rows[:max(1, min(1000, limit))]]}

    @r.post("/v1/diagnostics/preview", dependencies=A)
    async def diag_preview(): return diagnostics(core)

    @r.post("/v1/diagnostics/export", dependencies=A)
    async def diag_export():
        d = core.data_dir / "diagnostics"; d.mkdir(exist_ok=True)
        p = d / f"diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.json"; p.write_text(json.dumps(diagnostics(core), indent=2, default=str), "utf-8"); return {"path": str(p)}

    app.include_router(r)

    # ---- event stream ------------------------------------------------------------------------------------
    @app.websocket("/v1/events")
    async def events(sock: WebSocket):
        got = sock.headers.get("x-stonic-token") or sock.query_params.get("token", "")
        origin = sock.headers.get("origin")
        if not token or not hmac.compare_digest(got, token) or (origin and not re.match(r"^(null|file://|app://.*|http://(localhost|127\.0\.0\.1)(:\d+)?)$", origin)):
            await sock.close(code=4401); return
        await sock.accept(); q = core.bus.subscribe(); snap = snapshot(core); tx = {"last": snap["state"]}
        try:
            await sock.send_json({"v": 1, "type": "hello", "timestamp": iso(time.time()), "state": snap})
            while True:
                try: ev = await asyncio.wait_for(q.get(), 10)
                except asyncio.TimeoutError:
                    await sock.send_json({"v": 1, "type": "heartbeat", "timestamp": iso(time.time())}); continue
                for out in translate(core, ev, tx): await sock.send_json(out)
        except (WebSocketDisconnect, RuntimeError): pass
        finally: core.bus.unsubscribe(q)
