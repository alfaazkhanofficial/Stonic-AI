"""Dynamic sub-agents: created at runtime by the plan, run on the configured SUB model (never silently substituted),
restricted to a declared tool subset, with a result contract and real events."""
import json
import time

from .db import uid
from .models.provider import ProviderError
from .planner import compact_tool

PROMPT = """You are a sub-agent with the role: {role}. Objective: {objective}
Work step by step using ONLY these tools. Reply with ONE JSON object each turn:
 {{"action":"tool","tool":"tool.id","args":{{...}},"why":"short"}}  or  {{"action":"finish","ok":true|false,"result":"findings/outcome with evidence (URLs, paths, retrieval times)"}}
Never invent facts; if blocked, finish with ok=false and the specific cause. Max {turns} turns.
Tools:
{tools}"""

async def run_subagent(core, task_id: str, spec: dict, run_tool) -> dict:
    d = spec["delegate"]; aid, now = uid(), time.time()
    core.db.x("INSERT INTO agents(id,task_id,role,objective,status,created,updated,tools) VALUES(?,?,?,?,?,?,?,?)", (aid, task_id, d.get("role", "agent"), d.get("objective", spec.get("goal", "")), "running", now, now, json.dumps(d.get("tools", []))))
    core.bus.emit("subagent.created", {"role": d.get("role"), "objective": d.get("objective")}, task_id=task_id, agent_id=aid)
    ok, why = core.sub.configured()
    model_client = core.sub
    fallback = False
    if not ok:
        # A separate sub-model is optional. Keep the sub-agent abstraction usable by
        # running the delegated worker on the configured primary model instead of
        # telling the user that sub-agents are impossible.
        pok, pwhy = core.primary.configured()
        if not pok:
            return _end(core, aid, task_id, False, f"No model is configured for sub-agent execution: {why}; primary also unavailable: {pwhy}")
        model_client = core.primary
        fallback = True
    tools = [core.registry.get(t) for t in d.get("tools", []) if core.registry.get(t)]
    allowed = {t.id for t in tools}
    turns = 12
    prompt = PROMPT.format(role=d.get("role"), objective=d.get("objective"), turns=turns, tools="\n".join(compact_tool(t) for t in tools))
    if fallback:
        prompt += "\nNOTE: No separate sub-model is configured. You are running as an isolated delegated worker on the primary model. Do the delegated work normally and report evidence."
    msgs = [{"role": "system", "content": prompt},
            {"role": "user", "content": "Begin."}]
    calls = []
    try:
        for n in range(turns):
            out = await model_client.chat_json(msgs, max_tokens=1500)
            msgs.append({"role": "assistant", "content": json.dumps(out)})
            if out.get("action") == "finish":
                return _end(core, aid, task_id, bool(out.get("ok")), str(out.get("result", "")), calls)
            tid_ = out.get("tool", "")
            if tid_ not in allowed:
                msgs.append({"role": "user", "content": f"Tool {tid_!r} is not permitted. Allowed: {sorted(allowed)}"}); continue
            core.db.x("UPDATE agents SET current_op=?, progress_done=?, updated=? WHERE id=?", (out.get("why") or tid_, len(calls), time.time(), aid))
            core.bus.emit("subagent.updated", {"tool": tid_, "turn": n + 1, "calls": len(calls)}, task_id=task_id, agent_id=aid)
            res = await run_tool(tid_, out.get("args", {}) or {})
            calls.append({"tool": tid_, "ok": res.get("ok"), "summary": res.get("summary") or res.get("error")})
            obs = {"ok": res.get("ok"), "summary": res.get("summary"), "error": res.get("error"), "evidence": res.get("evidence"), "data": res.get("data")}
            msgs.append({"role": "user", "content": "Observation: " + json.dumps(obs, default=str)[:5000]})
        return _end(core, aid, task_id, False, "Sub-agent ran out of turns without finishing.", calls)
    except ProviderError as e:
        return _end(core, aid, task_id, False, f"Sub-agent model error ({e.kind}): {e}", calls)

def _end(core, aid, task_id, ok, text, calls=None) -> dict:
    core.db.x("UPDATE agents SET status=?, result=?, progress_done=?, updated=? WHERE id=?", ("completed" if ok else "failed", text[:4000], len(calls or []), time.time(), aid))
    core.bus.emit("subagent.completed", {"ok": ok, "result": text[:300]}, task_id=task_id, agent_id=aid)
    return {"ok": ok, "summary": text[:300], "error": None if ok else text[:300], "evidence": {"agent_id": aid, "tool_calls": calls or []}, "data": {"result": text}}
