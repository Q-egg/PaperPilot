"""Project-scoped memories and loss-aware prompt assembly with per-node limits."""

import math
import time
import uuid
from contextlib import contextmanager

from research_core.common.hash_utils import digest
from research_core.common.project_store import ProjectStore
from research_core.manuscript.text import norm
from research_core.rag.hybrid_retriever import HybridIndex, expand

from .context_builder import DEFAULT_BUDGETS, _required, build_context
from .snapshot import read_view, snapshot


class MemoryStore(ProjectStore):
    def __init__(self, root, user, project, *, clock=time.time, token_counter=None, budgets=None):
        super().__init__(root, user, project)
        self._configure(clock, token_counter, budgets)
        self._init_schema()

    def _configure(self, clock, token_counter, budgets):
        self.clock = clock
        # UTF-8 byte count is a conservative bound for ordinary byte-level BPE.
        # Production callers may supply the target model's tokenizer instead.
        self._byte_bound = token_counter is None
        self.count = token_counter or (lambda text: len(text.encode("utf-8")))
        self.budgets = {**DEFAULT_BUDGETS, **(budgets or {})}

    def _init_schema(self):
        with self.connect(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS memories (
                key TEXT PRIMARY KEY, text TEXT NOT NULL, source TEXT NOT NULL,
                source_version TEXT, version INTEGER NOT NULL, updated_at REAL NOT NULL,
                expires_at REAL, invalidated INTEGER NOT NULL DEFAULT 0)""")

    def _entry(self, row):
        entry = dict(row)
        entry["invalidated"] = bool(entry["invalidated"])
        end = entry["expires_at"]
        entry["active"] = not entry["invalidated"] and (end is None or end > self.clock())
        return entry

    def remember(self, text, source, *, key=None, expires_at=None, source_version=None):
        key = uuid.uuid4().hex if key is None else _required(key, "key")
        _required(text, "text")
        _required(source, "source")
        if expires_at is not None and not math.isfinite(expires_at):
            raise ValueError("expires_at must be a finite timestamp.")
        with self.connect(write=True) as db:
            if db.execute("SELECT 1 FROM memories WHERE key=?", (key,)).fetchone():
                raise ValueError("Memory key exists. Use correct() with its current version.")
            db.execute(
                """INSERT INTO memories
                (key, text, source, source_version, version, updated_at, expires_at)
                VALUES(?,?,?,?,1,?,?)""",
                (key, text, source, source_version, self.clock(), expires_at),
            )
            return self._entry(db.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone())

    def list(self, *, include_inactive=False):
        with self.connect() as db:
            return self._entries(db, include_inactive)

    def _entries(self, db, include_inactive=False):
        rows = db.execute("SELECT * FROM memories ORDER BY updated_at DESC, key")
        return [entry for entry in map(self._entry, rows) if include_inactive or entry["active"]]

    def snapshot(self):
        return snapshot(self)

    @contextmanager
    def publication(self, version):
        # Serialize the last version check and checkpoint publication with edits.
        with self.connect(write=True) as db:
            yield digest(self._entries(db)) == version

    def _read_view(self):
        return read_view(self)

    @staticmethod
    def _rank(rows, query):
        passages = [
            dict(text=row["text"], title="", section="", page=1, ordinal=i, doc_id=str(i))
            for i, row in enumerate(rows)
        ]
        index = HybridIndex(passages)
        # Exact substrings (including one-character queries) precede expanded matches.
        order = dict.fromkeys(i for i, row in enumerate(rows) if norm(query) in norm(row["text"]))
        for phrase in dict.fromkeys([query, expand(query)]):
            for hit in index.rank(phrase):
                order.setdefault(hit["ordinal"], None)
        return list(order)

    def search(self, query, limit=5):
        if not query.strip() or limit <= 0:
            return []
        rows = self._read_view()
        return [rows[i] for i in self._rank(rows, query)[:limit]]

    def correct(self, key, text, source, *, expected_version=None, source_version=None):
        _required(text, "text")
        _required(source, "source")
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone()
            if row is None:
                raise KeyError(key)
            if expected_version is not None and expected_version != row["version"]:
                raise ValueError("Stale memory version.")
            if source_version is None and row["source"] == source:
                source_version = row["source_version"]
            db.execute(
                """UPDATE memories SET text=?, source=?, source_version=?,
                version=version+1, updated_at=?, invalidated=0 WHERE key=?""",
                (text, source, source_version, self.clock(), key),
            )
            return self._entry(db.execute("SELECT * FROM memories WHERE key=?", (key,)).fetchone())

    def invalidate(self, source, source_version):
        """Invalidate records whose source no longer has the recorded version."""
        with self.connect(write=True) as db:
            return db.execute(
                """UPDATE memories SET invalidated=1, version=version+1, updated_at=?
                WHERE source=? AND source_version IS NOT ? AND invalidated=0""",
                (self.clock(), source, source_version),
            ).rowcount

    def delete(self, key, *, expected_version=None):
        with self.connect(write=True) as db:
            if expected_version is None:
                result = db.execute("DELETE FROM memories WHERE key=?", (key,))
            else:
                result = db.execute(
                    "DELETE FROM memories WHERE key=? AND version=?", (key, expected_version)
                )
            return bool(result.rowcount)

    def context(self, agent, *, shared=None, private=None, history=(), budget=None):
        return build_context(self, agent, shared=shared, private=private, history=history, budget=budget)
