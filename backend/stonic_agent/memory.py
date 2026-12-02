"""Local SQLite memory: provenance, confidence, FTS retrieval, dedupe, edit/delete. Secrets are never stored."""
import re
import time

from .db import DB, uid
from .redact import contains_secret

class Memory:
    def __init__(self, db: DB, emit):
        self.db, self.emit = db, emit

    @staticmethod
    def _norm(t: str) -> str:
        return re.sub(r"\s+", " ", t.strip().lower())

    def add(self, text: str, kind: str = "fact", provenance: str = "user-stated", confidence: float = 0.8, source_task: str | None = None) -> dict | None:
        text = text.strip()
        if not text or contains_secret(text) or re.search(r"(?i)\b(password|passcode|api key|token|cookie)\b\s*(is|=|:)", text):
            return None                                           # never persist credentials/secrets
        n = self._norm(text)
        for r in self.db.q("SELECT id,text FROM memories"):
            if self._norm(r["text"]) == n:                        # deduplicate
                self.db.x("UPDATE memories SET updated=?, confidence=MAX(confidence,?) WHERE id=?", (time.time(), confidence, r["id"]))
                return self.get(r["id"])
        i, now = uid(), time.time()
        self.db.x("INSERT INTO memories(id,text,kind,provenance,confidence,created,updated,source_task) VALUES(?,?,?,?,?,?,?,?)", (i, text, kind, provenance, confidence, now, now, source_task))
        self.db.x("INSERT INTO memories_fts(text,id) VALUES(?,?)", (text, i))
        self.emit("memory.updated", {"id": i, "op": "add"})
        return self.get(i)

    def get(self, i: str) -> dict | None:
        return self.db.one("SELECT * FROM memories WHERE id=?", (i,))

    def update(self, i: str, text: str) -> dict | None:
        if contains_secret(text): return None
        self.db.x("UPDATE memories SET text=?, updated=?, provenance='user-stated' WHERE id=?", (text, time.time(), i))
        self.db.x("DELETE FROM memories_fts WHERE id=?", (i,)); self.db.x("INSERT INTO memories_fts(text,id) VALUES(?,?)", (text, i))
        self.emit("memory.updated", {"id": i, "op": "update"})
        return self.get(i)

    def delete(self, i: str) -> None:
        self.db.x("DELETE FROM memories WHERE id=?", (i,)); self.db.x("DELETE FROM memories_fts WHERE id=?", (i,))
        self.emit("memory.updated", {"id": i, "op": "delete"})

    def search(self, query: str = "", limit: int = 20) -> list[dict]:
        if not query.strip():
            return self.db.q("SELECT * FROM memories ORDER BY updated DESC LIMIT ?", (limit,))
        words = re.findall(r"[A-Za-z0-9_]{3,}", query)
        if not words: return []
        fts = " OR ".join(f'"{w}"' for w in words[:12])
        try:
            return self.db.q("SELECT m.* FROM memories_fts f JOIN memories m ON m.id=f.id WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?", (fts, limit))
        except Exception:
            return []

    def prune(self, days: int) -> int:
        if days <= 0: return 0
        cut = time.time() - days * 86400
        old = self.db.q("SELECT id FROM memories WHERE updated<?", (cut,))
        for r in old: self.delete(r["id"])
        return len(old)
