"""Integration test: real agent service (HTTP) + a fake OpenAI-compatible provider. Run: python -m pytest tests -q  (or python tests/test_backend.py)"""
import json, os, sys, tempfile, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx, uvicorn
from fastapi import FastAPI, Request

TMP = Path(tempfile.mkdtemp())
os.environ.update(STONIC_DATA_DIR=str(TMP / "data"), STONIC_TOKEN="testtoken", STONIC_PROVIDER_API_KEY="nvapi-FAKEKEYFORTESTS123456")

# ---------------- fake provider ----------------
fake = FastAPI(); seen = {"sub_calls": 0}
@fake.get("/v1/models")
async def models(): return {"data": [{"id": "primary-model"}, {"id": "sub-model"}]}
@fake.post("/v1/chat/completions")
async def chat(req: Request):
    b = await req.json(); model = b["model"]; msgs = b["messages"]; last = msgs[-1]["content"]; sysm = msgs[0]["content"]
    def out(o): return {"choices": [{"message": {"content": json.dumps(o)}}]}
    if model == "sub-model":
        seen["sub_calls"] += 1
        if seen["sub_calls"] == 1: return out({"action": "tool", "tool": "fs.read_text", "args": {"path": str(TMP / "sub.txt")}, "why": "read"})
        return out({"action": "finish", "ok": True, "result": "sub read ok: " + last[:60]})
    if "Extract ONLY durable" in sysm: return out({"memories": [{"text": "User likes reports on Desktop", "kind": "preference", "provenance": "observed", "confidence": 0.6}]})
    if "Write the final answer" in sysm: return out({"summary": "SYNTH: report written."})
    if "The earlier plan hit a problem" in sysm:
        return out({"kind": "plan", "say": "retry", "steps": [{"id": "r1_1", "goal": "write fallback file", "tool": "fs.write_text", "args": {"path": str(TMP / "fallback.txt"), "content": "fallback"}, "expect": "file"}]})
    u = last.split("User: ")[-1]
    if "Plan invalid" in last: u = "badtool"
    W = lambda i, **kw: {"id": i, "goal": kw.pop("goal", i), **kw}
    if u.startswith("hello"): return out({"kind": "reply", "text": "Hi!"})
    if u.startswith("report"):
        p = str(TMP / "report.txt")
        return out({"kind": "plan", "say": "writing", "needs_synthesis": True, "steps": [
            W("s1", goal="write report", tool="fs.write_text", args={"path": p, "content": "AAPL report\nretrieved 2026"}),
            W("s2", goal="read it back", tool="fs.read_text", args={"path": "{{s1.data.path}}"}, depends_on=["s1"])]})
    if u.startswith("parallel"):
        return out({"kind": "plan", "steps": [W("a", tool="util.wait", args={"seconds": 1.5}), W("b", tool="util.wait", args={"seconds": 1.5}), W("c", tool="util.wait", args={"seconds": 1.5})]})
    if u.startswith("slow"): return out({"kind": "plan", "steps": [W("a", tool="util.wait", args={"seconds": 25})]})
    if u.startswith("fail"): return out({"kind": "plan", "steps": [W("s1", goal="read missing", tool="fs.read_text", args={"path": str(TMP / "nope.txt")})]})
    if u.startswith("badtool"): return out({"kind": "plan", "steps": [W("s1", tool="rm.rf", args={})]})
    if u.startswith("delegate"):
        (TMP / "sub.txt").write_text("subdata")
        return out({"kind": "plan", "steps": [W("s1", goal="research", delegate={"role": "file analyst", "objective": "read sub.txt", "tools": ["fs.read_text"]})]})
    if u.startswith("serial"):
        return out({"kind": "plan", "steps": [W("a", tool="test.desk", args={"n": 1}), W("b", tool="test.desk", args={"n": 2}), W("c", tool="test.desk", args={"n": 3})]})
    return out({"kind": "reply", "text": "?"})

def serve(app, port):
    s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")); threading.Thread(target=s.run, daemon=True).start(); time.sleep(0.8)

def main():
    serve(fake, 18991)
    from stonic_agent.app import create_app
    from stonic_agent.tools.registry import Tool
    api = create_app(); core = api.state.core
    spans = []
    async def desk(a, ctx):
        import asyncio; t0 = time.time(); await asyncio.sleep(0.4); spans.append((t0, time.time())); return {"ok": True, "summary": "desk", "evidence": {}}
    core.registry.register(Tool("test.desk", "test desktop op", {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}, desk, resources=["desktop"]))
    serve(api, 18992)
    H = {"Authorization": "Bearer testtoken"}; B = "http://127.0.0.1:18992"; c = httpx.Client(base_url=B, headers=H, timeout=30)
    ok = lambda name, cond, info="": (print(("PASS " if cond else "FAIL ") + name, info), cond)[1]
    results = []
    results.append(ok("unauthenticated rejected", httpx.get(B + "/health").status_code == 401))
    results.append(ok("bad origin rejected", httpx.get(B + "/health", headers={**H, "Origin": "http://evil.com"}).status_code == 403))
    results.append(ok("chat blocked while stopped", c.post("/chat", json={"text": "hello"}).status_code == 409))
    r = c.post("/start").json(); results.append(ok("start fails when model not configured (honest)", r["ok"] is False and "model ID is not set" in r["error"], r.get("error")))
    results.append(ok("orb stays standby after failed start", c.get("/snapshot").json()["orb"]["state"] == "standby"))
    c.put("/settings", json={"provider_base_url": "http://127.0.0.1:18991/v1", "primary_model": "primary-model", "sub_model": "sub-model"})
    r = c.post("/start").json(); results.append(ok("start succeeds with provider validation", r["ok"] is True, r))
    results.append(ok("orb after start (text-only until mic reports)", c.get("/snapshot").json()["orb"]["state"] == "ready"))
    c.post("/voice/state", json={"mic": "ok"}); results.append(ok("orb listening only after mic ok", c.get("/snapshot").json()["orb"]["state"] == "listening"))
    c.post("/voice/state", json={"muted": True}); results.append(ok("orb muted", c.get("/snapshot").json()["orb"]["state"] == "muted"))
    c.post("/voice/state", json={"muted": False})
    cid = c.post("/chats").json()["id"]
    def wait_task(tid, timeout=20):
        t0 = time.time()
        while time.time() - t0 < timeout:
            t = c.get(f"/tasks/{tid}").json()
            if t["status"] in ("completed", "failed", "cancelled"): return t
            time.sleep(0.2)
        return c.get(f"/tasks/{tid}").json()
    r = c.post("/chat", json={"text": "hello", "chat_id": cid}).json(); results.append(ok("plain reply path", r["kind"] == "reply"))
    r = c.post("/chat", json={"text": "report please", "chat_id": cid}).json(); t = wait_task(r["task_id"])
    results.append(ok("file task completed + verified", t["status"] == "completed" and t["outcome"] == "verified" and (TMP / "report.txt").read_text().startswith("AAPL"), t["summary"][:80]))
    results.append(ok("template passing between steps", all(s["status"] == "completed" for s in t["steps"])))
    results.append(ok("synthesis used model", "SYNTH" in t["summary"]))
    time.sleep(1); results.append(ok("memory extracted & stored", any("Desktop" in m["text"] for m in c.get("/memory").json())))
    t0 = time.time(); r = c.post("/chat", json={"text": "parallel", "chat_id": cid}).json(); t = wait_task(r["task_id"]); dt = time.time() - t0
    results.append(ok("independent steps run concurrently", t["status"] == "completed" and dt < 3.6, f"{dt:.1f}s for 3x1.5s"))
    r = c.post("/chat", json={"text": "serial", "chat_id": cid}).json(); t = wait_task(r["task_id"]); spans.sort()
    results.append(ok("shared desktop input serialized", t["status"] == "completed" and all(spans[i][1] <= spans[i + 1][0] + 0.01 for i in range(len(spans) - 1)) and len(spans) == 3))
    r = c.post("/chat", json={"text": "fail please", "chat_id": cid}).json(); t = wait_task(r["task_id"], 30)
    results.append(ok("failed step -> replan -> recovered", t["replans"] >= 1 and (TMP / "fallback.txt").exists(), f"status={t['status']} outcome={t['outcome']}"))
    results.append(ok("honest outcome when earlier step failed but replan fixed it", t["status"] == "completed"))
    r = c.post("/chat", json={"text": "badtool", "chat_id": cid}).json(); results.append(ok("invalid plan rejected, not executed", r["kind"] == "reply" and "valid plan" in c.get(f"/chats/{cid}/messages").json()[-1]["content"]))
    r = c.post("/chat", json={"text": "delegate it", "chat_id": cid}).json(); t = wait_task(r["task_id"])
    ag = c.get("/agents").json(); results.append(ok("dynamic subagent ran on sub model", t["status"] == "completed" and len(ag) == 1 and ag[0]["status"] == "completed" and ag[0]["role"] == "file analyst", ag[0]["result"][:50] if ag else ""))
    r = c.post("/chat", json={"text": "slow thing", "chat_id": cid}).json(); time.sleep(1); c.post(f"/tasks/{r['task_id']}/cancel"); t = wait_task(r["task_id"], 8)
    results.append(ok("cancellation works", t["status"] == "cancelled"))
    results.append(ok("cancel is idempotent", c.post(f"/tasks/{r['task_id']}/cancel").json()["cancelled"] is False))
    # queue capacity: 3 workers; submit 5 slow, 2 must be queued
    c.put("/settings", json={"max_concurrent_tasks": 2}); c.post("/stop"); c.post("/start")
    ids = [c.post("/chat", json={"text": "slow x", "chat_id": cid}).json()["task_id"] for _ in range(4)]; time.sleep(1.2)
    st = [c.get(f"/tasks/{i}").json()["status"] for i in ids]
    results.append(ok("bounded concurrency queues extra tasks", st.count("queued") == 2 and (st.count("running") + st.count("planning")) == 2, str(st)))
    c.post("/stop"); time.sleep(0.8)
    st = [c.get(f"/tasks/{i}").json()["status"] for i in ids]
    results.append(ok("Stop AI cancels running, preserves queued", st.count("cancelled") == 2 and st.count("queued") == 2, str(st)))
    results.append(ok("orb standby after stop", c.get("/snapshot").json()["orb"]["state"] == "standby"))
    # secrets
    c.put("/settings", json={"provider_base_url": "http://127.0.0.1:18991/v1"})
    ev = json.dumps(c.get("/logs").json()); results.append(ok("no secrets in logs/events", "FAKEKEYFORTESTS" not in ev and "testtoken" not in ev))
    import sqlite3; raw = b"".join(p.read_bytes() for p in (TMP / "data").glob("stonic.db*")); results.append(ok("no secrets in database", b"FAKEKEYFORTESTS" not in raw))
    print(f"\n{sum(results)}/{len(results)} passed"); sys.exit(0 if all(results) else 1)

if __name__ == "__main__": main()
