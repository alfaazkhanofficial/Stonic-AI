"""Durable task scheduler: bounded concurrency, dependency DAG execution, resource leases (shared desktop input is serialized),
cancellation, pause, retries, replanning, checkpoints, crash recovery, and evidence-based completion."""
import asyncio
import itertools
import json
import time
from typing import Any

from .db import uid
from .models.provider import ProviderError
from .planner import resolve
from .tools.registry import Tool

TERMINAL = {"completed", "failed", "cancelled"}
ALLOWED = {  # state machine (persisted transitions)
    "created": {"queued", "cancelled"}, "queued": {"planning", "running", "cancelled", "cancelling"},
    "planning": {"running", "failed", "cancelling", "cancelled", "queued"},
    "running": {"verifying", "retry_wait", "failed", "completed", "cancelling", "cancelled", "planning", "queued"},
    "retry_wait": {"running", "failed", "cancelling"}, "verifying": {"completed", "failed", "cancelling", "running"},
    "cancelling": {"cancelled"},
}

def j(x) -> str: return json.dumps(x, default=str)

class Scheduler:
    def __init__(self, core):
        self.c = core
        self.q: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self.seq = itertools.count()
        self.workers: list[asyncio.Task] = []
        self.running: dict[str, asyncio.Task] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.paused: dict[str, asyncio.Event] = {}
        self.confirms: dict[str, asyncio.Future] = {}
        self.user_paused: set[str] = set()
        self.intake_open = False
        self.sub_sem = asyncio.Semaphore(4)

    # ---- lifecycle -------------------------------------------------------------------------
    def start_workers(self) -> None:
        if any(not w.done() for w in self.workers): return
        n = max(1, int(self.c.settings()["max_concurrent_tasks"]))
        self.sub_sem = asyncio.Semaphore(max(1, int(self.c.settings()["max_subagents"])))
        self.workers = [asyncio.create_task(self._worker()) for _ in range(n)]
        self.intake_open = True
        for r in self.c.db.q("SELECT id,priority FROM tasks WHERE status='queued' ORDER BY created"):   # resume persisted queue
            if r["id"] not in self.running: self.q.put_nowait((-r["priority"], next(self.seq), r["id"]))

    async def stop_workers(self) -> None:
        self.intake_open = False
        while not self.q.empty(): self.q.get_nowait()          # drain first: queued tasks stay 'queued' in the DB and resume on next Start
        for tid in list(self.running): await self.cancel(tid, reason="Stop AI")
        for w in self.workers: w.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        self.workers = []

    def set_status(self, tid: str, new: str, **fields) -> None:
        row = self.c.db.one("SELECT status FROM tasks WHERE id=?", (tid,))
        if row and row["status"] != new and new not in ALLOWED.get(row["status"], set()) and row["status"] not in TERMINAL:
            pass  # tolerate unusual-but-safe edges (e.g. recovery) rather than wedge the task
        if row and row["status"] in TERMINAL: return
        sets = ["status=?", "updated=?"] + [f"{k}=?" for k in fields]
        self.c.db.x(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", [new, time.time(), *fields.values(), tid])
        self.c.bus.emit({"queued": "task.queued", "running": "task.started"}.get(new, "task.progress") if new in ("queued", "running") else "task.progress",
                        {"status": new, **fields}, task_id=tid)

    async def submit(self, goal: str, plan: dict | None = None, priority: int = 0, chat_id: str | None = None) -> str:
        tid, now = uid(), time.time()
        self.c.db.x("INSERT INTO tasks(id,goal,status,priority,created,updated,plan,chat_id) VALUES(?,?,?,?,?,?,?,?)", (tid, goal, "created", priority, now, now, j(plan) if plan else None, chat_id))
        self.c.bus.emit("task.created", {"goal": goal, "status": "created"}, task_id=tid)
        if plan: self._store_steps(tid, plan.get("steps", []))
        self.set_status(tid, "queued")
        self.q.put_nowait((-priority, next(self.seq), tid))
        return tid

    def _store_steps(self, tid: str, steps: list[dict]) -> None:
        for s in steps:
            self.c.db.x("INSERT OR REPLACE INTO steps(task_id,step_id,goal,tool,args,status,depends,spec,attempt) VALUES(?,?,?,?,?,?,?,?,0)",
                        (tid, s["id"], s.get("goal", ""), s.get("tool") or "delegate", j(s.get("args", {})), "pending", j(s.get("depends_on", []) or []), j(s)))
        self._progress(tid)

    def _progress(self, tid: str, op: str | None = None) -> None:
        rows = self.c.db.q("SELECT status FROM steps WHERE task_id=? AND status!='superseded'", (tid,))
        total, done = len(rows), sum(1 for r in rows if r["status"] == "completed")
        self.c.db.x("UPDATE tasks SET progress_done=?, progress_total=?, current_op=COALESCE(?,current_op), updated=? WHERE id=?", (done, total, op, time.time(), tid))
        self.c.bus.emit("task.progress", {"done": done, "total": total, "basis": "steps", "current_op": op}, task_id=tid)

    # ---- control ----------------------------------------------------------------------------
    async def cancel(self, tid: str, reason: str = "user") -> bool:
        row = self.c.db.one("SELECT status FROM tasks WHERE id=?", (tid,))
        if not row or row["status"] in TERMINAL: return False       # idempotent
        t = self.running.get(tid)
        if t and not t.done():
            self.set_status(tid, "cancelling")
            t.cancel()
            try: await asyncio.wait_for(asyncio.shield(t), 5)
            except BaseException: pass
        if (self.c.db.one("SELECT status FROM tasks WHERE id=?", (tid,)) or {}).get("status") not in TERMINAL:
            self._finish(tid, "cancelled", summary=f"Cancelled ({reason}).", outcome="cancelled")
        return True

    def pause(self, tid: str, on: bool) -> None:
        ev = self.paused.setdefault(tid, asyncio.Event())
        (self.user_paused.add if on else self.user_paused.discard)(tid)
        ev.clear() if on else ev.set()
        self.c.bus.emit("task.progress", {"paused": on}, task_id=tid)

    def confirm(self, tid: str, approved: bool) -> bool:
        f = self.confirms.get(tid)
        if f and not f.done(): f.set_result(approved); return True
        return False

    def _finish(self, tid: str, status: str, summary: str = "", error: str | None = None, outcome: str = "") -> None:
        row = self.c.db.one("SELECT status,chat_id FROM tasks WHERE id=?", (tid,))
        if not row or row["status"] in TERMINAL: return
        self.c.db.x("UPDATE tasks SET status=?, summary=?, error=?, outcome=?, updated=? WHERE id=?", (status, summary, error, outcome, time.time(), tid))
        self.c.bus.emit({"completed": "task.completed", "failed": "task.failed", "cancelled": "task.cancelled"}[status], {"summary": summary, "error": error, "outcome": outcome}, task_id=tid)
        if row["chat_id"]: self.c.add_message(row["chat_id"], "assistant", summary or error or status, tid)
        self.paused.pop(tid, None); self.user_paused.discard(tid)

    # ---- worker ---------------------------------------------------------------------------
    async def _worker(self) -> None:
        while True:
            _, _, tid = await self.q.get()
            row = self.c.db.one("SELECT status FROM tasks WHERE id=?", (tid,))
            if not row or row["status"] != "queued" or tid in self.running: continue
            t = asyncio.create_task(self._run_task(tid)); self.running[tid] = t
            try:
                await asyncio.wait({t})                 # never swallows cancellation of the worker itself
                if not t.cancelled(): t.exception()
            except asyncio.CancelledError:
                t.cancel(); raise
            finally: self.running.pop(tid, None)

    async def _run_task(self, tid: str) -> None:
        c = self.c
        try:
            task = c.db.one("SELECT * FROM tasks WHERE id=?", (tid,))
            pev = self.paused.setdefault(tid, asyncio.Event())
            if tid not in self.user_paused: pev.set()          # a pause requested while queued must survive start
            if not c.db.q("SELECT 1 FROM steps WHERE task_id=? LIMIT 1", (tid,)):
                self.set_status(tid, "planning")
                out = await c.planner.interpret(task["goal"], history=c.recent_messages(task["chat_id"]), active=[], sub_ok=c.sub.configured()[0])
                if out.get("kind") != "plan": return self._finish(tid, "completed", out.get("text", ""), outcome="unverified")
                self._store_steps(tid, out["steps"]); c.db.x("UPDATE tasks SET plan=? WHERE id=?", (j(out), tid)); plan = out
            else:
                plan = json.loads(task["plan"] or "{}")
                await self._reconcile(tid)
            self.set_status(tid, "running")
            start = float(task["created"])
            replans = 0
            while True:
                failed = await self._run_dag(tid, start)
                if not failed: break
                if replans >= int(c.settings()["max_replans"]): break
                replans += 1; c.db.x("UPDATE tasks SET replans=? WHERE id=?", (replans, tid))
                self.set_status(tid, "planning", current_op="replanning from observed state")
                steps = c.db.q("SELECT * FROM steps WHERE task_id=? AND status!='superseded'", (tid,))
                out = await c.planner.replan(task["goal"], steps, c.sub.configured()[0])
                if out.get("kind") != "plan": c.bus.emit("task.progress", {"note": out.get("reason", "")}, task_id=tid); break
                for s in steps:
                    if s["status"] in ("failed", "skipped", "pending"): c.db.x("UPDATE steps SET status='superseded' WHERE task_id=? AND step_id=?", (tid, s["step_id"]))
                self._store_steps(tid, out["steps"]); plan["needs_synthesis"] = plan.get("needs_synthesis") or out.get("needs_synthesis")
                self.set_status(tid, "running")
            await self._finalize(tid, task, plan)
        except asyncio.CancelledError:
            self._finish(tid, "cancelled", "Cancelled.", outcome="cancelled"); raise
        except ProviderError as e:
            self._finish(tid, "failed", f"Blocked: model provider problem ({e.kind}): {e}", str(e), "blocked")
            c.on_provider_problem(e)
        except Exception as e:
            c.log.exception("task crashed")
            self._finish(tid, "failed", f"Task failed unexpectedly: {type(e).__name__}: {e}", str(e), "blocked")

    async def _run_dag(self, tid: str, start: float) -> bool:
        """Run ready steps concurrently until none pending. Returns True if any live step failed."""
        while True:
            await self.paused[tid].wait()
            steps = {s["step_id"]: s for s in self.c.db.q("SELECT * FROM steps WHERE task_id=? AND status!='superseded'", (tid,))}
            pending = [s for s in steps.values() if s["status"] == "pending"]
            if not pending: break
            def deps_state(s):
                ds = json.loads(s["depends"] or "[]"); sts = [steps[d]["status"] if d in steps else "completed" for d in ds]
                return "failed" if any(x in ("failed", "skipped") for x in sts) else "ready" if all(x == "completed" for x in sts) else "wait"
            for s in pending:
                if deps_state(s) == "failed": self.c.db.x("UPDATE steps SET status='skipped' WHERE task_id=? AND step_id=?", (tid, s["step_id"]))
            ready = [s for s in pending if deps_state(s) == "ready"]
            if not ready: break
            await asyncio.gather(*[self._exec_step(tid, s, start) for s in ready[:4]])
        return any(s["status"] in ("failed", "skipped") for s in self.c.db.q("SELECT status FROM steps WHERE task_id=? AND status!='superseded'", (tid,)))

    def _scope(self, tid: str, start: float) -> dict:
        sc: dict[str, Any] = {"task_start": start, "now": time.time()}
        for s in self.c.db.q("SELECT step_id,evidence FROM steps WHERE task_id=? AND status='completed'", (tid,)):
            try: sc[s["step_id"]] = json.loads(s["evidence"] or "{}").get("_result", {})
            except Exception: pass
        return sc

    async def _exec_step(self, tid: str, s: dict, start: float) -> None:
        c, sid = self.c, s["step_id"]
        spec = json.loads(s["spec"] or "{}")
        c.db.x("UPDATE steps SET status='running', started=?, attempt=attempt+1 WHERE task_id=? AND step_id=?", (time.time(), tid, sid))
        c.bus.emit("task.step.started", {"step": sid, "goal": s["goal"], "tool": s["tool"]}, task_id=tid)
        self._progress(tid, s["goal"])
        try:
            if spec.get("sensitive") and c.settings()["confirm_high_risk"]:
                if not await self._ask(tid, sid, s["goal"]): return self._step_end(tid, sid, False, {"ok": False, "error": "User declined this sensitive action", "evidence": {"declined": True}})
            if spec.get("delegate"):
                async with self.sub_sem: res = await c.run_subagent(tid, spec, lambda tool, args: self.run_tool(tid, tool, args, start))
            else:
                res = await self.run_tool(tid, spec["tool"], spec.get("args", {}), start, retries=int(spec.get("retries", 0)))
        except asyncio.CancelledError: raise
        except Exception as e:
            res = {"ok": False, "error": f"{type(e).__name__}: {e}", "evidence": {}}
        self._step_end(tid, sid, bool(res.get("ok")), res)

    def _step_end(self, tid: str, sid: str, ok: bool, res: dict) -> None:
        ev = {"summary": res.get("summary"), "error": res.get("error"), **(res.get("evidence") or {})}
        ev["_result"] = {"data": res.get("data", {}), "evidence": res.get("evidence", {}), "summary": res.get("summary"), "ok": ok}
        self.c.db.x("UPDATE steps SET status=?, evidence=?, ended=? WHERE task_id=? AND step_id=?", ("completed" if ok else "failed", j(ev), time.time(), tid, sid))
        self.c.bus.emit("task.step.completed", {"step": sid, "ok": ok, "summary": res.get("summary"), "error": res.get("error")}, task_id=tid)
        self._progress(tid)

    async def run_tool(self, tid: str, tool_id: str, args: dict, start: float, retries: int = 0, agent_id: str | None = None) -> dict:
        c = self.c
        tool: Tool | None = c.registry.get(tool_id)
        if not tool: return {"ok": False, "error": f"unknown tool {tool_id}", "evidence": {}}
        ok, why = tool.check()
        if not ok: return {"ok": False, "error": f"tool unavailable: {why}", "evidence": {}}
        try: args = resolve(args, self._scope(tid, start))
        except Exception as e: return {"ok": False, "error": f"could not resolve argument reference: {e}", "evidence": {}}
        err = c.registry.validate_args(tool, args)
        if err: return {"ok": False, "error": f"invalid arguments: {err}", "evidence": {}}
        keys = tool.resource_keys(args)
        ctx = {"emit": lambda t, d: c.bus.emit(t, d, task_id=tid, agent_id=agent_id), "settings": c.settings, "data_dir": c.data_dir, "task_id": tid}
        res: dict = {}
        for attempt in range(retries + 1):
            held = [self.locks.setdefault(k, asyncio.Lock()) for k in keys]
            if any(l.locked() for l in held): self._progress(tid, f"waiting for {', '.join(keys)}")
            for l in held: await l.acquire()                         # sorted order: deadlock-free
            try:
                if keys and "desktop" in keys: c.bus.emit("computer.control", {"active": True}, task_id=tid)
                res = await c.registry.run(tool, args, ctx)
            finally:
                for l in reversed(held): l.release()
                if "desktop" in keys and not self.locks["desktop"].locked(): c.bus.emit("computer.control", {"active": False}, task_id=tid)
            if res.get("ok") or attempt == retries or not tool.idempotent: break
            await asyncio.sleep(1 + attempt)
        res.setdefault("evidence", {})
        return res

    async def _ask(self, tid: str, sid: str, goal: str) -> bool:
        fut = asyncio.get_running_loop().create_future(); self.confirms[tid] = fut
        self.c.bus.emit("task.confirmation", {"step": sid, "question": f"Allow this sensitive action? {goal}"}, task_id=tid)
        try: return await asyncio.wait_for(fut, 600)
        except asyncio.TimeoutError: return False
        finally: self.confirms.pop(tid, None)

    async def _reconcile(self, tid: str) -> None:
        """After a restart, compare checkpoints with actual state before resuming: never blindly repeat a possibly-completed step."""
        for s in self.c.db.q("SELECT * FROM steps WHERE task_id=? AND status='running'", (tid,)):
            spec = json.loads(s["spec"] or "{}"); tool = self.c.registry.get(spec.get("tool", ""))
            found = None
            if tool and tool.reconcile:
                try: found = tool.reconcile(resolve(spec.get("args", {}), self._scope(tid, time.time())))
                except Exception: found = None
            if found: self._step_end(tid, s["step_id"], True, found)
            elif tool and tool.idempotent: self.c.db.x("UPDATE steps SET status='pending' WHERE task_id=? AND step_id=?", (tid, s["step_id"]))
            else: self._step_end(tid, s["step_id"], False, {"ok": False, "error": "Interrupted by restart; effect on the system is unknown, so it was not repeated blindly.", "evidence": {"interrupted": True}})

    async def recover(self) -> int:
        rows = self.c.db.q("SELECT id FROM tasks WHERE status IN ('planning','running','verifying','retry_wait','cancelling','created')")
        for r in rows:
            self.c.db.x("UPDATE tasks SET status='queued', updated=? WHERE id=?", (time.time(), r["id"]))
            self.c.bus.emit("task.queued", {"status": "queued", "recovered": True}, task_id=r["id"])
        return len(rows)

    # ---- completion with evidence ----------------------------------------------------------
    async def _finalize(self, tid: str, task: dict, plan: dict) -> None:
        c = self.c
        self.set_status(tid, "verifying", current_op="verifying outcome")
        steps = c.db.q("SELECT * FROM steps WHERE task_id=? AND status!='superseded' ORDER BY rowid", (tid,))
        done = [s for s in steps if s["status"] == "completed"]
        bad = [s for s in steps if s["status"] != "completed"]
        evs = {s["step_id"]: json.loads(s["evidence"] or "{}") for s in steps}
        unverified_tail = bool(done) and evs[done[-1]["step_id"]].get("state_change_verified") is False or any(evs[s["step_id"]].get("verified") is False for s in done)
        lines = [f"✓ {s['goal']} — {evs[s['step_id']].get('summary') or 'ok'}" for s in done] + [f"✗ {s['goal']} — {evs[s['step_id']].get('error') or s['status']}" for s in bad]
        det = "\n".join(lines)
        if bad: outcome, status = ("partial" if done else "blocked"), "failed"
        elif unverified_tail: outcome, status = "unverified", "completed"
        else: outcome, status = "verified", "completed"
        summary = det
        if plan.get("needs_synthesis") and done:
            try:
                ev = [{"goal": s["goal"], "evidence": {k: v for k, v in evs[s["step_id"]].items() if k != "_result"}, "data": (evs[s["step_id"]].get("_result", {}).get("data"))} for s in done]
                out = await c.planner.m.chat_json([{"role": "system", "content": "Write the final answer for the user from the EVIDENCE only. Never add facts absent from evidence; cite source URLs and retrieval times for time-sensitive facts; state limitations. Return JSON {\"summary\":\"...\"}."},
                                                   {"role": "user", "content": "Goal: " + task["goal"] + "\nEvidence: " + json.dumps(ev, default=str)[:12000]}], max_tokens=1500)
                summary = (out.get("summary") or det) + ("\n\n" + det if bad else "")
            except ProviderError as e:
                summary = det + f"\n(Could not generate analysis: {e})"
        if outcome == "unverified": summary += "\nNote: the last UI action's effect was not independently verified."
        c.bus.emit("task.verification", {"outcome": outcome, "completed": len(done), "failed": len(bad)}, task_id=tid)
        self._finish(tid, status, summary, error=None if not bad else "; ".join((evs[s["step_id"]].get("error") or s["status"]) for s in bad)[:500], outcome=outcome)
        if status == "completed": asyncio.create_task(c.extract_memory(tid, task["goal"], summary))
