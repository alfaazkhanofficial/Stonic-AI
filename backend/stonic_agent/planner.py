"""Planner: interpret -> validated plan -> replan from observed evidence. The model only proposes plans over REGISTERED, typed tools;
nothing here is a task-specific workflow or intent catalogue."""
import json
import re
import time
from datetime import datetime

from .models.provider import ModelClient, ProviderError
from .tools.registry import Registry

SYSTEM = """You are {name}, the planning core of a voice-first autonomous Windows desktop agent.
Style: {style} Language: {language}. {extra}
Decide how to handle the user's message and answer with exactly ONE JSON object (no prose):
 {{"kind":"reply","text":"..."}}  for conversation/questions that need no action. Ask a clarifying question here ONLY if ambiguity blocks safe progress.
 {{"kind":"control","action":"cancel|pause|resume|status","target":"<task id or null>","text":"short reply"}}  to control running tasks.
 {{"kind":"plan","say":"one short acknowledgement","needs_synthesis":true|false,"steps":[STEP,...]}}  to act.
STEP = {{"id":"s1","goal":"...","tool":"tool.id","args":{{...}},"depends_on":[],"expect":"observable result that proves success","sensitive":false,"retries":0}}
 or delegated STEP = {{"id":"s2","goal":"...","delegate":{{"role":"<role you choose>","objective":"...","tools":["tool.id",...]}},"depends_on":[],"expect":"..."}}
Rules:
- Use ONLY the listed tools and their exact argument names. There is no shell and no code execution. Never invent facts: gather data with tools and cite sources.
- Reference earlier outputs as "{{{{s1.data.field}}}}" (list index as .0). Built-ins: "{{{{task_start}}}}" (epoch seconds when the task began). An argument that is exactly one template keeps its type.
- Steps with no dependency run in parallel (shared mouse/keyboard/focus steps are serialized automatically). Add depends_on only when needed.
- Prefer app.launch/window.list/ui.inspect/ui.act (UI Automation) before pixel input; after UI-changing steps add an observing/verifying step (e.g. ui.inspect, screen.capture, fs.list_dir with modified_after={{{{task_start}}}}).
- If an app may be missing: app.discover; if not installed use web.search then web.open on the OFFICIAL site and say the desktop app is missing. Never install software silently or bypass UAC.
- Mark "sensitive":true for deleting many files, publishing/sending externally, purchases, account/security changes, or transferring sensitive data.
- Set needs_synthesis=true when the final answer requires analysis/recommendation from gathered evidence (research, analytics, reports).
- Be honest: if a tool is unavailable or a goal is impossible with these tools, say so in a reply instead of faking a plan.
Time now: {now} (epoch {epoch}). Desktop folders can be written as Desktop/, Documents/, Downloads/, Pictures/ prefixes.
Sub-agents available: {subs}. If a separate sub-model is not configured, delegation may still run as an isolated worker on the primary model; do not claim delegation is impossible merely because the sub-model is empty."""

REPLAN = """The earlier plan hit a problem. Using the EVIDENCE of completed steps and the failure reasons, return ONE JSON object:
 {"kind":"plan","say":"...","needs_synthesis":bool,"steps":[NEW STEPS ONLY, ids must be new e.g. r1_1, may depend on completed step ids]}
 or {"kind":"give_up","reason":"specific honest cause","text":"what was actually accomplished and what is blocked"}.
Do NOT repeat steps that already completed. Change approach if the same approach failed."""

def compact_tool(t) -> str:
    sp = t.spec(); props = sp["input_schema"].get("properties", {}); req = set(sp["input_schema"].get("required", []))
    args = ", ".join(f"{k}{'*' if k in req else ''}:{v.get('type','any')}" for k, v in props.items())
    return f"- {sp['id']}({args}) [{sp['risk']}{', desktop' if 'desktop' in sp['resources'] else ''}] {sp['purpose']}"

class Planner:
    def __init__(self, primary: ModelClient, registry: Registry, settings_fn, memory):
        self.m, self.reg, self.settings, self.memory = primary, registry, settings_fn, memory

    def _system(self, goal: str, sub_ok: bool) -> str:
        s = self.settings(); soul = s["soul"]; now = datetime.now().astimezone()
        tools = "\n".join(compact_tool(t) for t in self.reg.discover(goal, 24))
        princ = [x.strip() for x in str(soul.get("principles", "")).splitlines() if x.strip()]
        extra = "\n".join(x for x in (str(soul.get("identity", "")).strip(), ("Principles:\n" + "\n".join("- " + x for x in princ)) if princ else "", str(soul.get("extra", "")).strip()) if x)
        return SYSTEM.format(name=soul["name"], style=soul["style"], language=soul["language"], extra=extra,
                             now=now.isoformat(timespec="seconds"), epoch=int(time.time()), subs="yes (use delegate for independent specialised subtasks)" if sub_ok else "NOT configured - do not use delegate") + "\nTools:\n" + tools

    async def interpret(self, text: str, *, history: list[dict], active: list[dict], sub_ok: bool) -> dict:
        mem = self.memory.search(text, 6)
        ctx = ""
        if mem: ctx += "Relevant memory (label provenance; may be stale):\n" + "\n".join(f"- [{m['provenance']}] {m['text']}" for m in mem) + "\n"
        if active: ctx += "Active/queued tasks:\n" + "\n".join(f"- {t['id']}: {t['goal'][:80]} ({t['status']})" for t in active) + "\n"
        msgs = [{"role": "system", "content": self._system(text, sub_ok)}]
        msgs += [{"role": h["role"], "content": h["content"][:600]} for h in history[-8:]]
        msgs.append({"role": "user", "content": (ctx + "User: " + text).strip()})
        out = await self.m.chat_json(msgs, max_tokens=2500)
        for _ in range(2):                                    # validate + repair
            if out.get("kind") != "plan": return out
            problems = self.validate(out.get("steps", []), sub_ok)
            if not problems: return out
            msgs += [{"role": "assistant", "content": json.dumps(out)}, {"role": "user", "content": "Plan invalid: " + "; ".join(problems) + ". Return a corrected JSON object."}]
            out = await self.m.chat_json(msgs, max_tokens=2500)
        if out.get("kind") == "plan" and self.validate(out.get("steps", []), sub_ok):
            return {"kind": "reply", "text": "I could not build a valid plan with the available tools: " + "; ".join(self.validate(out.get("steps", []), sub_ok))}
        return out

    async def replan(self, goal: str, steps: list[dict], sub_ok: bool) -> dict:
        digest = [{"id": s["step_id"], "goal": s["goal"], "tool": s["tool"], "status": s["status"],
                   "evidence": (json.loads(s["evidence"]) if s["evidence"] else None)} for s in steps]
        msgs = [{"role": "system", "content": self._system(goal, sub_ok) + "\n" + REPLAN},
                {"role": "user", "content": "Goal: " + goal + "\nSTEPS+EVIDENCE:\n" + json.dumps(digest, default=str)[:9000]}]
        out = await self.m.chat_json(msgs, max_tokens=2500)
        if out.get("kind") == "plan":
            ids = {s["step_id"] for s in steps}
            problems = self.validate(out.get("steps", []), sub_ok, known=ids)
            if problems: return {"kind": "give_up", "reason": "replan invalid: " + "; ".join(problems), "text": ""}
        return out

    def validate(self, steps: list, sub_ok: bool, known: set | None = None) -> list[str]:
        known = set(known or ()); problems = []; ids = []
        if not isinstance(steps, list) or not steps: return ["plan has no steps"]
        for s in steps:
            sid = s.get("id")
            if not sid or sid in ids or sid in known: problems.append(f"bad/duplicate step id {sid!r}"); continue
            ids.append(sid)
        for s in steps:
            for d in s.get("depends_on", []) or []:
                if d not in ids and d not in known: problems.append(f"{s.get('id')} depends on unknown {d}")
            if s.get("delegate"):
                if not sub_ok: problems.append("delegate used but sub-agent model not configured")
                for tid in s["delegate"].get("tools", []):
                    if not self.reg.get(tid): problems.append(f"delegate tool {tid} unknown")
                continue
            t = self.reg.get(s.get("tool", ""))
            if not t: problems.append(f"{s.get('id')}: unknown tool {s.get('tool')!r}"); continue
            ok, why = t.check()
            if not ok: problems.append(f"{t.id} unavailable: {why}")
            args = s.get("args", {}) or {}
            if not any("{{" in json.dumps(v) for v in args.values()):
                e = Registry.validate_args(t, args)
                if e: problems.append(f"{s['id']} {t.id}: {e}")
        # cycle check
        deps = {s["id"]: set(s.get("depends_on", []) or []) & set(ids) for s in steps if s.get("id")}
        done: set = set()
        while deps:
            ready = [k for k, v in deps.items() if v <= done]
            if not ready: problems.append("dependency cycle"); break
            for k in ready: done.add(k); deps.pop(k)
        return problems

_TPL = re.compile(r"\{\{\s*([A-Za-z0-9_\.]+)\s*\}\}")

def resolve(value, scope: dict):
    """Resolve {{sX.data.field}} templates; an exact single template keeps its original type."""
    def lookup(path: str):
        cur = scope
        for part in path.split("."):
            if isinstance(cur, list): cur = cur[int(part)]
            elif isinstance(cur, dict): cur = cur[part]
            else: raise KeyError(path)
        return cur
    if isinstance(value, str):
        m = _TPL.fullmatch(value.strip())
        if m: return lookup(m.group(1))
        return _TPL.sub(lambda mm: str(lookup(mm.group(1))), value)
    if isinstance(value, list): return [resolve(v, scope) for v in value]
    if isinstance(value, dict): return {k: resolve(v, scope) for k, v in value.items()}
    return value
