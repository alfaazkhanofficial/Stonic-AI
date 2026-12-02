import asyncio
import json
import time
import uuid
from collections import deque
from typing import Any

from .db import DB
from .redact import redact_obj

PERSIST = {"task.created", "task.queued", "task.started", "task.step.started", "task.step.completed", "task.verification",
           "task.completed", "task.failed", "task.cancelled", "task.confirmation", "subagent.created", "subagent.completed",
           "agent.lifecycle", "provider.health", "memory.updated", "computer.action"}

class EventBus:
    """Versioned structured events: persisted (selected types) and fanned out to all websocket clients."""
    def __init__(self, db: DB):
        self.db = db
        self.subs: set[asyncio.Queue] = set()
        self.recent: deque = deque(maxlen=400)

    def emit(self, type_: str, data: dict | None = None, task_id: str | None = None, agent_id: str | None = None) -> dict:
        ev = {"v": 1, "id": uuid.uuid4().hex[:12], "ts": time.time(), "type": type_, "task_id": task_id,
              "agent_id": agent_id, "data": redact_obj(data or {})}
        self.recent.append(ev)
        if type_ in PERSIST:
            try:
                self.db.x("INSERT INTO events(id,ts,type,task_id,agent_id,data) VALUES(?,?,?,?,?,?)",
                          (ev["id"], ev["ts"], type_, task_id, agent_id, json.dumps(ev["data"], default=str)))
            except Exception:
                pass
        for q in list(self.subs):
            try: q.put_nowait(ev)
            except asyncio.QueueFull: pass
        return ev

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self.subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subs.discard(q)

    def history(self, limit: int = 200) -> list[dict]:
        rows = self.db.q("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))
        for r in rows:
            r["data"] = json.loads(r["data"] or "{}")
        return list(reversed(rows))
