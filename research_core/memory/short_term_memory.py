"""Bounded, project-scoped conversation history with optimistic concurrency."""
import json
import time
from uuid import uuid4

from research_core.common.hash_utils import scope_digest as digest
from research_core.common.project_store import ProjectStore


class SessionMemory(ProjectStore):
    """A thread only contains user requests and public agent decisions, never scratchpads."""

    def __init__(self, root, user, project, *, ttl=86400, window=8, clock=time.time):
        super().__init__(root, user, project)
        if type(window) is not int or not 1 <= window <= 100 or not 0 < ttl <= 2592000:
            raise ValueError("无效的会话保留策略。")
        self.ttl, self.window, self.clock = ttl, window, clock
        with self.connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                thread TEXT PRIMARY KEY, version TEXT NOT NULL, expires REAL NOT NULL,
                turns TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires)")

    def _id(self, thread):
        if not isinstance(thread, str) or not thread.strip() or len(thread) > 120:
            raise ValueError("会话标识须为 1 到 120 个字符。")
        return digest(self.scope, thread)

    def _load(self, db, key):
        db.execute("DELETE FROM sessions WHERE expires<=?", (self.clock(),))
        row = db.execute("SELECT version,turns FROM sessions WHERE thread=?", (key,)).fetchone()
        return (row["version"], json.loads(row["turns"])) if row else ("", [])

    def read(self, thread):
        with self.connect(write=True) as db:
            return self._load(db, self._id(thread))

    def append(self, thread, turn, *, expected_version):
        key, version = self._id(thread), uuid4().hex
        with self.connect(write=True) as db:
            prior, turns = self._load(db, key)
            if expected_version != prior:
                raise ValueError("会话已变化或过期，请先检查最新消息。")
            turns.append(turn)
            db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)",
                       (key, version, self.clock() + self.ttl,
                        json.dumps(turns[-self.window:], ensure_ascii=False, allow_nan=False)))
        return version

    def clear(self, thread):
        # Tombstone also invalidates a concurrent in-flight first turn.
        with self.connect(write=True) as db:
            db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?,?,?)",
                       (self._id(thread), uuid4().hex, self.clock() + self.ttl, "[]"))
