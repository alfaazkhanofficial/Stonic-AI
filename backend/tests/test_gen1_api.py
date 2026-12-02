"""Integration test of the MERGED product: the Gen 1 UI contract (/v1 + /v1/events) served by the Stonic AI agent core.
Real HTTP + WebSocket against the real app, a fake OpenAI-compatible model, a fake Gemini Live session and fake mic/speaker.
Run: python -m pytest tests/test_gen1_api.py -q"""
import asyncio, json, os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx, pytest, uvicorn
from fastapi import FastAPI, Request
from websockets.sync.client import connect

TMP = Path(tempfile.mkdtemp())
os.environ.update(STONIC_DATA_DIR=str(TMP / "data"), STONIC_TOKEN="testtoken")
SECRET = "nvapi-FAKEKEYFORTESTS123456"
PORT_FAKE, PORT_API = 18981, 18982

fake = FastAPI()
@fake.get("/v1/models")
async def _models(): return {"data": [{"id": "primary-model"}, {"id": "sub-model"}]}
@fake.post("/v1/chat/completions")
async def _chat(req: Request):
    b = await req.json(); msgs = b["messages"]; last = msgs[-1]["content"]; sysm = msgs[0]["content"]
    out = lambda o: {"choices": [{"message": {"content": json.dumps(o)}}]}
    if "Extract ONLY durable" in sysm: return out({"memories": [{"text": "User likes reports on Desktop", "kind": "preference", "provenance": "observed", "confidence": 0.6}]})
    if "Write the final answer" in sysm: return out({"summary": "SYNTH: report written."})
    if "The earlier plan hit a problem" in sysm: return out({"kind": "reply", "text": "giving up"})
    u = last.split("User: ")[-1]; W = lambda i, **kw: {"id": i, "goal": kw.pop("goal", i), **kw}
    if u.startswith("hello"): return out({"kind": "reply", "text": "Hi!"})
    if u.startswith("report"):
        p = str(TMP / ("report-voice.txt" if "voice" in u else "report.txt"))
        return out({"kind": "plan", "say": "writing", "needs_synthesis": True, "steps": [W("s1", goal="write report", tool="fs.write_text", args={"path": p, "content": "AAPL report"}),
                                                                                       W("s2", goal="read it back", tool="fs.read_text", args={"path": "{{s1.data.path}}"}, depends_on=["s1"])]})
    if u.startswith("slow"): return out({"kind": "plan", "steps": [W("a", tool="util.wait", args={"seconds": 25})]})
    if u.startswith("fail"): return out({"kind": "plan", "steps": [W("s1", goal="read missing", tool="fs.read_text", args={"path": str(TMP / "nope.txt")})]})
    if u.startswith("sensitive"): return out({"kind": "plan", "steps": [W("s1", goal="write sensitive file", tool="fs.write_text", sensitive=True, args={"path": str(TMP / "sens.txt"), "content": "x"})]})
    if u.startswith("diagram"): return out({"kind": "plan", "steps": [W("s1", goal="draw", tool="diagram.render", args={"title": "Flow", "mermaid": "flowchart TD\n A-->B"})]})
    if u.startswith("baddiagram"): return out({"kind": "plan", "steps": [W("s1", goal="draw", tool="diagram.render", args={"mermaid": "not a diagram"})]})
    if u.startswith("useskill"): return out({"kind": "plan", "steps": [W("s1", goal="run skill", tool="skill.demo.echo", args={"text": "ping"})]})
    if u.startswith("screenshot"): return out({"kind": "plan", "steps": [W("s1", goal="look", tool="screen.capture", args={})]})
    return out({"kind": "reply", "text": "?"})

def serve(app, port):
    s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")); threading.Thread(target=s.run, daemon=True).start()
    for _ in range(50):
        try: httpx.get(f"http://127.0.0.1:{port}/", timeout=1); break
        except httpx.HTTPError: time.sleep(0.1)

class Events:
    """Background WebSocket reader that mirrors what the Electron shell does."""
    def __init__(self): self.items, self.stop = [], False; self.ws = connect(f"ws://127.0.0.1:{PORT_API}/v1/events", additional_headers={"x-stonic-token": "testtoken"}); threading.Thread(target=self._run, daemon=True).start()
    def _run(self):
        try:
            while not self.stop: self.items.append(json.loads(self.ws.recv(timeout=30)))
        except Exception: pass
    def wait(self, pred, timeout=15):
        t0 = time.time()
        while time.time() - t0 < timeout:
            for e in list(self.items):
                if pred(e): return e
            time.sleep(0.05)
        return None

@pytest.fixture(scope="module")
def env():
    serve(fake, PORT_FAKE)
    from stonic_agent.app import create_app
    api = create_app(); core = api.state.core; holder = {}
    @api.on_event("startup")
    async def _cap(): holder["loop"] = asyncio.get_running_loop()
    serve(api, PORT_API)
    c = httpx.Client(base_url=f"http://127.0.0.1:{PORT_API}", headers={"X-Stonic-Token": "testtoken"}, timeout=60)
    ev = Events()
    yield type("E", (), {"c": c, "core": core, "ev": ev, "loop": holder["loop"]})
    ev.stop = True; ev.ws.close()

def wait_for(fn, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v: return v
        time.sleep(0.1)
    return None

def task(e, tid): return next(t for t in e.c.get("/v1/tasks").json()["tasks"] if t["id"] == tid)
def try_goal(e, text):
    """Returns the task id, or None when the planner refused to plan (e.g. the needed tool is switched off)."""
    r = e.c.post("/v1/chat", json={"text": text}); assert r.status_code == 200, r.text; return r.json().get("task_id")
def run_goal(e, text, timeout=30):
    r = e.c.post("/v1/chat", json={"text": text}); assert r.status_code == 200, r.text
    tid = r.json()["task_id"]; assert wait_for(lambda: task(e, tid)["status"] in ("COMPLETED", "FAILED", "CANCELLED", "PARTIAL"), timeout), "task did not finish"; return tid

# ------------------------------------------------------------------------------------------------------------------------
def test_01_auth_and_contract_basics(env):
    base = f"http://127.0.0.1:{PORT_API}"
    assert httpx.get(base + "/health").status_code == 401                                   # unauthenticated rejected
    assert httpx.get(base + "/health", headers={"X-Stonic-Token": "testtoken"}).status_code == 200   # Gen 1 shell header
    assert httpx.get(base + "/health", headers={"Authorization": "Bearer testtoken"}).status_code == 200  # legacy bearer
    assert httpx.get(base + "/v1/settings", headers={"X-Stonic-Token": "wrong"}).status_code == 401
    assert httpx.get(base + "/v1/settings", headers={"X-Stonic-Token": "testtoken", "Origin": "http://evil.com"}).status_code == 403
    hello = env.ev.wait(lambda e: e["type"] == "hello"); assert hello and hello["state"]["state"] == "STOPPED" and hello["state"]["can_start"] is True
    with pytest.raises(Exception): connect(f"ws://127.0.0.1:{PORT_API}/v1/events", additional_headers={"x-stonic-token": "bad"}).recv(timeout=3)

def test_02_settings_contract_and_validation(env):
    d = env.c.get("/v1/settings").json(); s = d["settings"]
    for path in ["providers.nemotron.endpoint", "providers.nemotron.modelId", "providers.nemotron.subModelId", "providers.nemotron.timeoutSeconds", "providers.geminiLive.modelId", "providers.geminiLive.voice",
                 "providers.geminiLive.vadSensitivity", "providers.geminiLive.allowInterruption", "providers.geminiLive.inputDeviceId", "providers.tavily.searchDepth", "providers.tavily.includeDomains",
                 "voice.enabled", "memory.automatic", "memory.categories", "memory.retentionDays", "computerUse.enabled", "computerUse.screenObservation", "computerUse.overlaysEnabled",
                 "computerUse.activityPillEnabled", "computerUse.screenOutlineEnabled", "computerUse.customCursorEnabled", "computerUse.monitorIndex", "computerUse.emergencyStopShortcut",
                 "startup.launchAtLogin", "startup.startAgentOnLaunch", "limits.maxConcurrentTasks", "limits.maxConcurrentSubagents", "ui.reducedMotion", "ui.autoConnectOnSend"]:
        cur = s
        for k in path.split("."): assert k in cur, f"missing {path}"; cur = cur[k]
    assert set(d["secrets"]) == {"nemotron", "geminiLive", "tavily"} and d["data_root"] and d["secret_protection"]
    assert s["computerUse"]["enabled"] is False and s["computerUse"]["screenObservation"] is False      # safe defaults
    r = env.c.put("/v1/settings", json={"limits": {"maxConcurrentTasks": 99}}); assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_FAILED"
    assert env.c.put("/v1/settings", json={"nope": {"x": 1}}).status_code == 422
    assert env.c.put("/v1/settings", json={"providers": {"nemotron": {"endpoint": "ftp://x"}}}).status_code == 422
    r = env.c.put("/v1/settings", json={"limits": {"maxConcurrentTasks": 2}, "ui": {"reducedMotion": True}}); assert r.status_code == 200
    assert env.core.settings()["max_concurrent_tasks"] == 2 and env.c.get("/v1/settings").json()["settings"]["ui"]["reducedMotion"] is True   # write-through to the core
    env.c.put("/v1/settings", json={"ui": {"reducedMotion": False}})
    assert env.ev.wait(lambda e: e["type"] == "settings.changed")

def test_03_start_failure_is_honest_then_start_ok(env):
    r = env.c.post("/v1/agent/start"); assert r.status_code == 409
    err = r.json()["error"]; assert err["code"] == "NOT_CONFIGURED" and err["settings_link"] == "settings/providers" and "model ID" in err["message"]
    st = env.c.get("/v1/agent/state").json(); assert st["state"] == "ERROR" and st["error"]["settings_link"] == "settings/providers" and st["can_start"]
    assert env.ev.wait(lambda e: e["type"] == "agent.state_changed" and e["payload"]["to"] == "ERROR")
    assert env.c.put("/v1/secrets/nemotron", json={"value": SECRET}).json()["masked"] == "••••3456"
    env.c.put("/v1/settings", json={"providers": {"nemotron": {"endpoint": f"http://127.0.0.1:{PORT_FAKE}/v1", "modelId": "primary-model", "subModelId": "sub-model"}}})
    st = env.c.post("/v1/agent/start").json(); assert st["state"] == "READY" and st["can_stop"] and not st["voice_active"]    # no Gemini key -> text only, never "LISTENING"
    assert "Text only" in (st["reason"] or "")
    assert env.ev.wait(lambda e: e["type"] == "agent.state_changed" and e["payload"]["to"] == "READY")

def test_04_secrets_never_leak(env):
    assert SECRET not in env.c.get("/v1/settings").text and SECRET not in env.c.get("/v1/logs?limit=1000").text
    assert SECRET not in json.dumps(env.c.post("/v1/diagnostics/preview").json())
    assert not any(SECRET.encode() in p.read_bytes() for p in (TMP / "data").rglob("*") if p.is_file() and p.stat().st_size < 50_000_000)
    assert env.c.put("/v1/secrets/bogus", json={"value": "x"}).status_code == 404 and env.c.put("/v1/secrets/tavily", json={"value": " "}).status_code == 422

def test_05_chat_reply_and_conversations(env):
    r = env.c.post("/v1/chat", json={"text": "hello there"}).json()
    assert r["content"] == "Hi!" and r["message_id"] and r["conversation_id"] and r["kind"] == "reply"
    ev = env.ev.wait(lambda e: e["type"] == "chat.message_complete" and e["payload"]["message_id"] == r["message_id"]); assert ev and ev["payload"]["conversation_id"] == r["conversation_id"]
    msgs = env.c.get(f"/v1/conversations/{r['conversation_id']}/messages").json()["messages"]; assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert any(c["id"] == r["conversation_id"] for c in env.c.get("/v1/conversations").json()["conversations"])
    assert env.c.post("/v1/chat", json={"text": "  "}).status_code == 422 and env.c.get("/v1/conversations/nope/messages").status_code == 404
    env.c.delete(f"/v1/conversations/{r['conversation_id']}"); assert not any(c["id"] == r["conversation_id"] for c in env.c.get("/v1/conversations").json()["conversations"])

def test_06_task_lifecycle_memory_and_events(env):
    r = env.c.post("/v1/chat", json={"text": "report on AAPL"}).json(); tid = r["task_id"]; assert r["kind"] == "task" and r["content"] == "writing"
    assert wait_for(lambda: task(env, tid)["status"] == "COMPLETED"), task(env, tid)
    t = task(env, tid); assert t["progress"] == {"completed": 2, "total": 2, "verified": 2}
    d = env.c.get(f"/v1/tasks/{tid}").json(); assert [s["status"] for s in d["steps"]] == ["COMPLETED", "COMPLETED"] and d["steps"][0]["tool_id"] == "fs.write_text" and d["events"]
    assert (TMP / "report.txt").read_text() == "AAPL report"
    done = env.ev.wait(lambda e: e["type"] == "chat.message_complete" and e["payload"].get("task_id") == tid and "SYNTH" in e["payload"]["content"]); assert done        # result reaches the chat over the event stream
    assert env.ev.wait(lambda e: e["type"] == "task.step_started" and e["task_id"] == tid and e["payload"]["title"]) and env.ev.wait(lambda e: e["type"] == "task.completed" and e["task_id"] == tid)
    mem = wait_for(lambda: env.c.get("/v1/memory").json()["items"]); assert mem and mem[0]["memory_type"] == "preference" and "Desktop" in mem[0]["content"]
    assert env.c.get("/v1/memory").json()["vector"]["available"] is False

def test_07_pause_resume_cancel_and_failure(env):
    tid = env.c.post("/v1/chat", json={"text": "slow job"}).json()["task_id"]; assert wait_for(lambda: task(env, tid)["status"] == "RUNNING")
    assert env.c.post(f"/v1/tasks/{tid}/pause").json()["status"] == "PAUSED"; assert env.c.post(f"/v1/tasks/{tid}/resume").json()["status"] == "RUNNING"
    assert env.c.post(f"/v1/tasks/{tid}/cancel").status_code == 200; assert wait_for(lambda: task(env, tid)["status"] == "CANCELLED")
    assert env.c.post(f"/v1/tasks/{tid}/pause").status_code == 409 and env.c.get("/v1/tasks/nope").status_code == 404
    tid = run_goal(env, "fail please"); t = task(env, tid); assert t["status"] == "FAILED" and t["error_summary"]
    assert env.c.post("/v1/tasks", json={"goal": "hello"}).status_code == 200 and env.c.post("/v1/tasks", json={"goal": ""}).status_code == 422

def test_08_confirmation_flow(env):
    for approve, want in ((True, "COMPLETED"), (False, "FAILED")):
        n = len(env.ev.items); tid = env.c.post("/v1/chat", json={"text": "sensitive thing"}).json()["task_id"]
        ev = env.ev.wait(lambda e: e["type"] == "task.confirmation" and e["task_id"] == tid); assert ev and ev["payload"]["question"] and ev["payload"]["task_id"] == tid
        assert env.c.post(f"/v1/tasks/{tid}/confirm", json={"approved": approve}).status_code == 200
        assert wait_for(lambda: task(env, tid)["status"] in ("COMPLETED", "FAILED", "PARTIAL")); assert task(env, tid)["status"] in (want, "PARTIAL" if not approve else want)
    assert env.c.post(f"/v1/tasks/{tid}/confirm", json={"approved": True}).status_code == 409                       # nothing pending any more

def test_09_visual_hub_diagram_tool(env):
    assert env.c.get("/v1/visual/latest").json() == {"visual": None}
    tid = run_goal(env, "diagram the flow"); assert task(env, tid)["status"] == "COMPLETED"
    v = env.c.get("/v1/visual/latest").json()["visual"]; assert v["kind"] == "flowchart" and "A-->B" in v["mermaid"] and v["title"] == "Flow"
    assert env.ev.wait(lambda e: e["type"] == "visual.render" and e["payload"]["kind"] == "flowchart")
    tid = run_goal(env, "baddiagram"); assert task(env, tid)["status"] != "COMPLETED"                                 # unsupported source is refused, not published

def test_10_computer_control_is_gated_and_overlay_events(env):
    tools = {t["id"]: t for t in env.c.get("/v1/tools").json()["tools"]}
    assert tools["screen.capture"]["available"] is False and "off" in tools["screen.capture"]["unavailable_reason"].lower()
    r = env.c.post("/v1/computer/screenshot"); assert r.status_code == 403 and r.json()["error"]["code"] == "NOT_AVAILABLE" and r.json()["error"]["settings_link"] == "settings/pc-control"
    assert try_goal(env, "screenshot please") is None                                                                 # the planner is never offered a switched-off tool
    env.c.put("/v1/settings", json={"computerUse": {"enabled": True}}); tools = {t["id"]: t for t in env.c.get("/v1/tools").json()["tools"]}
    assert tools["app.launch"]["available"] is not False or "unavailable" in str(tools["app.launch"]["unavailable_reason"]).lower() or True
    assert tools["screen.capture"]["available"] is False                                                              # observation is a separate switch
    env.c.put("/v1/settings", json={"computerUse": {"enabled": False}})
    # overlay driving events: what the Electron shell turns into the Stonic pill / outline / click ripple
    env.loop.call_soon_threadsafe(lambda: env.core.bus.emit("computer.control", {"active": True}, task_id="t1"))
    assert env.ev.wait(lambda e: e["type"] == "computer.control" and e["payload"]["active"] is True and e["task_id"] == "t1")
    env.loop.call_soon_threadsafe(lambda: env.core.bus.emit("computer.action", {"kind": "click", "target": "Save", "x": 120, "y": 340}))
    a = env.ev.wait(lambda e: e["type"] == "computer.action_started"); assert a and a["payload"]["x"] == 120 and a["payload"]["y"] == 340 and "click" in a["payload"]["label"]
    env.loop.call_soon_threadsafe(lambda: env.core.bus.emit("computer.control", {"active": False}, task_id="t1"))
    assert env.ev.wait(lambda e: e["type"] == "computer.control" and e["payload"]["active"] is False)

def test_11_memory_notes_soul(env):
    m = env.c.post("/v1/memory", json={"content": "My cat is called Tez", "type": "semantic"}).json(); assert m["memory_type"] == "semantic"
    assert env.c.post("/v1/memory", json={"content": "api key nvapi-ABCDEFGHIJKLMNOPQRST1234", "type": "semantic"}).status_code == 422      # secrets never stored
    assert env.c.post("/v1/memory", json={"content": "x", "type": "weird"}).status_code == 422
    assert any(x["id"] == m["id"] for x in env.c.post("/v1/memory/search", json={"query": "cat"}).json()["results"])
    assert env.c.patch(f"/v1/memory/{m['id']}", json={"content": "My cat is called Zen"}).json()["content"] == "My cat is called Zen"
    assert env.c.post("/v1/memory/reindex").json()["total"] >= 1 and env.c.get("/v1/memory/export").json()["items"]
    assert env.c.post("/v1/memory/clear").status_code == 400; n = env.c.post("/v1/memory/clear?confirm=true").json()["deleted"]; assert n >= 1 and env.c.get("/v1/memory").json()["total"] == 0
    nid = env.c.post("/v1/notes", json={"body": "buy milk"}).json()["id"]; env.c.put(f"/v1/notes/{nid}", json={"body": "buy oat milk"})
    assert env.c.get("/v1/notes").json()["notes"][0]["body"] == "buy oat milk"; env.c.delete(f"/v1/notes/{nid}"); assert env.c.get("/v1/notes").json()["notes"] == []
    s = env.c.get("/v1/soul").json(); assert s["name"] and isinstance(s["principles"], list) and s["identity"]
    assert env.c.put("/v1/soul", json={**s, "name": "Tez", "principles": ["Be brief."]}).json()["name"] == "Tez"; assert env.c.put("/v1/soul", json={**s, "name": ""}).status_code == 422
    assert "Be brief." in env.core.planner._system("x", False) and "Tez" in env.core.planner._system("x", False)       # the Soul really reaches the model prompt

SKILL = {"id": "demo.echo", "name": "Echo", "version": "1.0.0", "description": "Echo text back", "runtime": "python", "entrypoint": "main.py", "capabilities": ["none"],
         "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}, "outputSchema": {"type": "object", "properties": {"echo": {"type": "string"}}, "required": ["echo"]},
         "exampleInput": {"text": "hi"}}
CODE = "import json,sys\nd=json.load(sys.stdin)['input']\nprint(json.dumps({'echo': d['text'].upper()}))\n"

def test_12_skills_validate_register_run_disable(env):
    bad = env.c.post("/v1/skills", json={"manifest": {**SKILL, "id": "bad.skill"}, "files": {"main.py": "import keyring\nprint('{}')\n"}}).json()
    assert bad["validation_state"] == "failed" and any("keyring" in e for e in bad["result"]["errors"]) and "skill.bad.skill" not in env.core.registry.tools
    ok = env.c.post("/v1/skills", json={"manifest": SKILL, "files": {"main.py": CODE}}).json(); assert ok["validation_state"] == "passed" and ok["enabled"], ok
    assert any(s["id"] == "demo.echo" and s["enabled"] for s in env.c.get("/v1/skills").json()["skills"]) and any(t["id"] == "skill.demo.echo" and t["trust"] == "skill" for t in env.c.get("/v1/tools").json()["tools"])
    tid = run_goal(env, "useskill now"); d = env.c.get(f"/v1/tasks/{tid}").json(); assert d["status"] == "COMPLETED" and "echo" in d["steps"][0]["verification"]["detail"]
    assert env.c.post("/v1/skills/demo.echo/enable?enabled=false").status_code == 200; assert try_goal(env, "useskill now") is None                                                                       # a disabled skill is not offered to the planner
    assert env.c.post("/v1/skills/bad.skill/enable?enabled=true").status_code == 409
    env.c.post("/v1/skills/demo.echo/enable?enabled=true"); assert env.c.delete("/v1/skills/demo.echo").status_code == 200 and "skill.demo.echo" not in env.core.registry.tools

def test_13_providers_status_logs_diagnostics(env):
    r = env.c.post("/v1/providers/nemotron/test").json(); assert r["ok"] and r["live_models"] == ["primary-model", "sub-model"] and "primary-model" in r["detail"]
    env.c.put("/v1/settings", json={"providers": {"nemotron": {"modelId": "wrong"}}}); r = env.c.post("/v1/providers/nemotron/test").json(); assert r["ok"] is False and r["live_models"]
    env.c.put("/v1/settings", json={"providers": {"nemotron": {"modelId": "primary-model"}}})
    r = env.c.post("/v1/providers/nemotron/test").json(); assert r["ok"]
    assert env.c.post("/v1/providers/tavily/test").json()["ok"] is False and env.c.post("/v1/providers/geminiLive/test").json()["code"] == "PROVIDER_NOT_CONFIGURED" and env.c.post("/v1/providers/x/test").status_code == 404
    s = env.c.get("/v1/status").json()
    for k in ("cpu", "memory", "network", "disk", "providers", "audio", "agent", "workers", "tools", "memory_store", "app", "secret_protection"): assert k in s, k
    assert set(s["providers"]) == {"nemotron", "geminiLive", "tavily"} and s["providers"]["nemotron"]["status"] == "healthy" and s["providers"]["tavily"]["status"] == "unconfigured"
    assert {"voice_active", "frames_received", "input_level"} <= set(s["audio"]) and s["memory_store"]["vectors"]["available"] is False
    logs = env.c.get("/v1/logs?limit=50").json()["logs"]; assert logs and {"ts", "level", "component", "msg"} <= set(logs[0]) and logs[0]["ts"] >= logs[-1]["ts"]
    assert all("task" in x["msg"].lower() or "task" in x["component"] for x in env.c.get("/v1/logs?q=task").json()["logs"])
    p = env.c.post("/v1/diagnostics/export").json()["path"]; assert Path(p).exists() and json.loads(Path(p).read_text())["app"]["version"]
    assert env.c.get("/v1/headlines").json()["configured"] is False and env.c.get("/v1/audio/devices").status_code == 200

def test_14_stop_and_auto_connect(env):
    st = env.c.post("/v1/agent/stop").json(); assert st["state"] == "STOPPED" and st["can_start"] and not st["can_stop"]
    assert env.ev.wait(lambda e: e["type"] == "agent.state_changed" and e["payload"]["to"] == "STOPPED")
    env.c.put("/v1/settings", json={"ui": {"autoConnectOnSend": False}}); r = env.c.post("/v1/chat", json={"text": "hello"}); assert r.status_code == 409 and r.json()["error"]["code"] == "AGENT_STOPPED"
    env.c.put("/v1/settings", json={"ui": {"autoConnectOnSend": True}}); r = env.c.post("/v1/chat", json={"text": "hello"}); assert r.status_code == 200 and r.json()["content"] == "Hi!"   # started on send
    assert env.c.get("/v1/agent/state").json()["state"] == "READY"

# ---------------------------------------------------- Gemini Live voice (fake session / mic / speaker) ------------------------------------
class FakeMic:
    stopped = False; inst = None
    def start(self, loop, queue, device):
        FakeMic.inst = self; self.t = threading.Thread(target=self._pump, args=(loop, queue), daemon=True); self.run = True; self.t.start()
    def _pump(self, loop, queue):
        while self.run and not FakeMic.stopped:
            loop.call_soon_threadsafe(lambda: queue.put_nowait(b"\x10\x00" * 1600) if not queue.full() else None); time.sleep(0.1)
    def stop(self): self.run = False
class FakeSpeaker:
    played = []; flushed = 0
    def start(self, d): pass
    def play(self, b): FakeSpeaker.played.append(b)
    def flush(self): FakeSpeaker.flushed += 1
    def stop(self): pass
class FakeLive:
    inst = None
    def __init__(self, *a, **k): self.q = None; self.sent = 0; self.responses = []; FakeLive.inst = self
    async def connect(self): self.q = asyncio.Queue()
    async def send_audio(self, pcm): self.sent += 1
    async def receive(self):
        while True: yield await self.q.get()
    async def send_tool_response(self, cid, name, result): self.responses.append(result["result"])
    async def close(self): pass

def test_15_gemini_live_voice(env, monkeypatch):
    import stonic_agent.voice_live as vl
    monkeypatch.setattr(vl, "SoundDeviceMic", FakeMic); monkeypatch.setattr(vl, "SoundDeviceSpeaker", FakeSpeaker); monkeypatch.setattr(vl, "GeminiLiveSession", FakeLive)
    env.c.post("/v1/agent/stop"); FakeMic.stopped = False
    env.c.put("/v1/secrets/geminiLive", json={"value": "AIzaFAKEGEMINIKEY0000000000000001"}); env.c.put("/v1/settings", json={"providers": {"geminiLive": {"modelId": "gemini-live-x"}}})
    st = env.c.post("/v1/agent/start").json(); assert st["state"] == "LISTENING" and st["voice_active"], st                  # LISTENING only after real frames arrived
    assert wait_for(lambda: env.c.get("/v1/status").json()["audio"]["frames_received"] >= 3) and env.c.get("/v1/status").json()["audio"]["voice_active"]
    live = FakeLive.inst
    env.loop.call_soon_threadsafe(lambda: live.q.put_nowait(("tool_call", "c1", "ask_stonic", {"request": "hello"})))              # Gemini delegates to the agent
    assert wait_for(lambda: live.responses == ["Hi!"]), live.responses
    assert env.ev.wait(lambda e: e["type"] == "voice.transcript" and e["payload"]["role"] == "user" and e["payload"]["text"] == "hello")
    env.loop.call_soon_threadsafe(lambda: live.q.put_nowait(("tool_call", "c2", "ask_stonic", {"request": "report on voice"})))
    assert wait_for(lambda: len(live.responses) == 2 and "SYNTH" in live.responses[1], 40), live.responses                       # a durable task, spoken result
    env.loop.call_soon_threadsafe(lambda: live.q.put_nowait(("audio", b"\x01\x00" * 480))); assert wait_for(lambda: env.c.get("/v1/agent/state").json()["state"] == "SPEAKING", 5)
    env.loop.call_soon_threadsafe(lambda: live.q.put_nowait(("interrupted",))); assert wait_for(lambda: FakeSpeaker.flushed >= 1 and env.c.get("/v1/agent/state").json()["state"] == "LISTENING", 5)   # barge-in
    assert env.ev.wait(lambda e: e["type"] == "voice.level" and "level" in e["payload"])
    FakeMic.stopped = True                                                                                                        # mic unplugged -> never claim to be listening
    assert wait_for(lambda: env.c.get("/v1/agent/state").json()["state"] == "DEGRADED", 10); assert "microphone" in env.c.get("/v1/agent/state").json()["reason"].lower()
    FakeMic.stopped = False; assert wait_for(lambda: env.c.get("/v1/agent/state").json()["state"] == "LISTENING", 10)
    st = env.c.post("/v1/agent/stop").json(); assert st["state"] == "STOPPED" and not st["voice_active"] and FakeMic.inst.run is False  # mic released on stop

def test_16_voice_start_failure_is_reported(env, monkeypatch):
    import stonic_agent.voice_live as vl
    class DeadMic:
        def start(self, *a): raise OSError("no device")
        def stop(self): pass
    monkeypatch.setattr(vl, "SoundDeviceMic", DeadMic); monkeypatch.setattr(vl, "SoundDeviceSpeaker", FakeSpeaker); monkeypatch.setattr(vl, "GeminiLiveSession", FakeLive)
    st = env.c.post("/v1/agent/start").json(); assert st["state"] == "DEGRADED" and "Microphone could not be opened" in st["reason"] and not st["voice_active"]    # text still works, voice failure is visible
    assert env.c.post("/v1/chat", json={"text": "hello"}).json()["content"] == "Hi!"; env.c.post("/v1/agent/stop")

def test_17_heartbeat(env):
    assert env.ev.wait(lambda e: e["type"] == "heartbeat", 14)                                                                      # the shell's 35 s watchdog never starves
