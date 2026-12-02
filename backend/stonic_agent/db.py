import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION = 2
MIGRATIONS = {
    1: """
    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE tasks(id TEXT PRIMARY KEY, goal TEXT NOT NULL, status TEXT NOT NULL, priority INTEGER DEFAULT 0,
        created REAL, updated REAL, plan TEXT, summary TEXT, error TEXT, outcome TEXT, chat_id TEXT, parent_id TEXT,
        replans INTEGER DEFAULT 0, progress_done INTEGER DEFAULT 0, progress_total INTEGER DEFAULT 0, current_op TEXT);
    CREATE TABLE steps(task_id TEXT, step_id TEXT, goal TEXT, tool TEXT, args TEXT, status TEXT, evidence TEXT,
        attempt INTEGER DEFAULT 0, started REAL, ended REAL, depends TEXT, spec TEXT, PRIMARY KEY(task_id, step_id));
    CREATE TABLE events(id TEXT PRIMARY KEY, ts REAL, type TEXT, task_id TEXT, agent_id TEXT, data TEXT);
    CREATE INDEX events_ts ON events(ts);
    CREATE TABLE agents(id TEXT PRIMARY KEY, task_id TEXT, role TEXT, objective TEXT, status TEXT, progress_done INTEGER DEFAULT 0,
        current_op TEXT, result TEXT, created REAL, updated REAL, tools TEXT);
    CREATE TABLE memories(id TEXT PRIMARY KEY, text TEXT NOT NULL, kind TEXT, provenance TEXT, confidence REAL,
        created REAL, updated REAL, source_task TEXT);
    CREATE VIRTUAL TABLE memories_fts USING fts5(text, id UNINDEXED);
    CREATE TABLE chats(id TEXT PRIMARY KEY, title TEXT, created REAL, updated REAL);
    CREATE TABLE messages(id TEXT PRIMARY KEY, chat_id TEXT, role TEXT, content TEXT, ts REAL, task_id TEXT);
    CREATE TABLE notes(id TEXT PRIMARY KEY, text TEXT, created REAL, updated REAL);
    """,
    2: """
    CREATE TABLE skills(id TEXT PRIMARY KEY, name TEXT, version TEXT, manifest TEXT, source_type TEXT, validation_state TEXT,
        enabled INTEGER DEFAULT 0, created REAL, updated REAL, last_test_result TEXT);
    CREATE TABLE skill_runs(id TEXT PRIMARY KEY, skill_id TEXT, started REAL, finished REAL, ok INTEGER, summary TEXT);
    """,
}

def uid() -> str:
    return uuid.uuid4().hex[:12]

class DB:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._migrate()

    def _migrate(self) -> None:
        cur = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for v in range(cur + 1, SCHEMA_VERSION + 1):
            with self.lock:
                self.conn.execute("BEGIN")
                try:
                    for stmt in MIGRATIONS[v].split(";"):
                        if stmt.strip():
                            self.conn.execute(stmt)
                    self.conn.execute(f"PRAGMA user_version={v}")
                    self.conn.execute("COMMIT")
                except Exception:
                    self.conn.execute("ROLLBACK")
                    raise

    def q(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        r = self.q(sql, params)
        return r[0] if r else None

    def x(self, sql: str, params: Iterable[Any] = ()) -> None:
        with self.lock:
            self.conn.execute(sql, tuple(params))

    # settings --------------------------------------------------------
    def get_settings(self, defaults: dict) -> dict:
        out = dict(defaults)
        for r in self.q("SELECT key,value FROM settings"):
            try: out[r["key"]] = json.loads(r["value"])
            except Exception: pass
        return out

    def set_setting(self, key: str, value: Any) -> None:
        self.x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    def now(self) -> float:
        return time.time()
