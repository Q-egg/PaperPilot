"""Process-shared coordination and metadata journal for a local workflow service.

No prompt, response body, exception message, API credential, or raw user/project
identifier belongs in this journal. A write receipt is a private artifact,
separate from trace data and never included in the exporter.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from secrets import token_hex
import sqlite3
import time
from typing import Callable

_DATABASES = {}
_SEARCH_CACHES = {}


def bind_database(root, factory, *, search_cache=None):
    """Install a service-specific backend for just this state root."""
    _DATABASES[Path(root).resolve()] = factory
    if search_cache:
        _SEARCH_CACHES[Path(root).resolve()] = search_cache


def search_cache(root):
    return _SEARCH_CACHES.get(Path(root).resolve())


_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL,
    trace TEXT NOT NULL, owner TEXT NOT NULL, project TEXT NOT NULL,
    parent TEXT NOT NULL, node TEXT NOT NULL, event TEXT NOT NULL,
    started REAL NOT NULL, elapsed REAL NOT NULL, status TEXT NOT NULL,
    kind TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, operation TEXT NOT NULL,
    attempt INTEGER NOT NULL, tokens INTEGER NOT NULL, cost REAL NOT NULL,
    source TEXT NOT NULL, retry_after REAL, pid INTEGER NOT NULL, running INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS task_history ON events(trace,seq);
CREATE INDEX IF NOT EXISTS provider_window ON events(kind,provider,started);
CREATE INDEX IF NOT EXISTS dashboard_window ON events(started+elapsed);
CREATE INDEX IF NOT EXISTS active ON events(running) WHERE running=1;
CREATE TABLE IF NOT EXISTS waiting(
    id TEXT PRIMARY KEY, trace TEXT, owner TEXT, project TEXT, kind TEXT, provider TEXT,
    pid INTEGER, expires REAL
);
CREATE TABLE IF NOT EXISTS breakers(
    target TEXT PRIMARY KEY, opened_until REAL NOT NULL, probe TEXT NOT NULL,
    closed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cooldowns(
    kind TEXT, provider TEXT, ready REAL, PRIMARY KEY (kind, provider)
);
CREATE TABLE IF NOT EXISTS writes(
    receipt TEXT PRIMARY KEY, trace TEXT NOT NULL, state TEXT NOT NULL,
    owner_attempt TEXT NOT NULL, checksum TEXT, updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts(
    event_id TEXT PRIMARY KEY, call_id TEXT NOT NULL, http_status INTEGER
);
CREATE VIEW IF NOT EXISTS detailed_events AS
    SELECT events.*, attempts.call_id, attempts.http_status FROM events
    LEFT JOIN attempts ON attempts.event_id=events.id;
PRAGMA user_version=2;
"""


def digest(*parts) -> str:
    return sha256(json.dumps(parts, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def safe_label(value: str) -> str:
    """Only permit short machine labels. Hash free text/credentials, even locally."""
    if not value:
        return ""
    if (not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", value)
            or re.search(r"(?i)(?:^sk[-_]|^pk[-_]|bearer|password|secret|api[-_]?key|eyJ[A-Za-z0-9])", value)
            or re.fullmatch(r"[a-zA-Z0-9]{24,}", value)):
        return "id-" + digest(value)[:12]
    return value


@dataclass(frozen=True)
class Scope:
    root: Path
    task_id: str
    user_id: str
    project_id: str
    node: str
    version: str = ""
    deadline: float | None = None
    max_cost: float | None = None
    cancelled: Callable[[], bool] | None = None
    span: str = field(default_factory=lambda: token_hex(8))

    @property
    def trace(self) -> str:
        return digest(self.user_id, self.project_id, self.task_id)[:32]

    @property
    def owner(self) -> str:
        return digest(self.user_id)

    @property
    def project(self) -> str:
        return digest(self.project_id)

    @property
    def label(self) -> str:
        # A section title can be private. Keep its node type and a stable suffix.
        if re.fullmatch(r"(?:write|revise|review|supplement)(?::[0-9]{1,4})?"
                        r"(?::(?:abstract|introduction|related|method|experiments|conclusion))?",
                        self.node):
            return self.node
        node_type = re.split(r"[:/.\[]", self.node, 1)[0]
        if node_type not in {
            "outline", "search", "literature", "plot", "plotting", "figures", "intent",
            "draft", "write", "section", "review", "compile", "rewrite", "plan",
            "verify", "repair", "fact_check", "evidence", "final", "workflow",
            "supplement", "research", "recheck", "retrieve", "revision", "revise", "check",
        }:
            node_type = "agent"
        return node_type if node_type == self.node else node_type + "-" + digest(self.node)[:10]


@dataclass(frozen=True)
class Target:
    kind: str = ""
    provider: str = ""
    operation: str = ""
    model: str = ""

    @property
    def key(self) -> str:
        return digest(self.kind, self.provider, self.model, self.operation)


@contextmanager
def database(root, *, write=True):
    backend = _DATABASES.get(Path(root).resolve())
    if backend:
        with backend(write=write) as db:
            yield db
        return
    directory = Path(root) / ".service"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(directory / "runtime.db", timeout=5, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] < 2:
            db.executescript(_SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db


def append(db, scope: Scope, event: str, status: str, target=Target(), *,
           started=None, elapsed=0., attempt=0, tokens=0, cost=0., source="measured",
           retry_after=None, running=False, span=None):
    """Append already classified metadata. One row per attempt, including failures."""
    span = span or token_hex(8)
    parent = "" if event in ("workflow", "node") else scope.span
    db.execute(
        """INSERT INTO events(id,trace,owner,project,parent,node,event,started,elapsed,status,
           kind,provider,model,operation,attempt,tokens,cost,source,retry_after,pid,running)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (span, scope.trace, scope.owner, scope.project, parent, scope.label, event,
         time.time() if started is None else started, elapsed, safe_label(status),
         target.kind, target.provider, target.model, target.operation, attempt,
         tokens, cost, source, retry_after, getattr(db, "process_id", os.getpid()), int(running)),
    )
    return span


def clear_abandoned(db, now: float):
    """Do not wait for a network timeout to release slots after a process dies."""
    db.execute("DELETE FROM waiting WHERE expires <= ?", (now,))
    for row in db.execute("SELECT pid FROM events WHERE running=1 UNION SELECT pid FROM waiting"):
        pid = row[0]
        if pid == getattr(db, "process_id", os.getpid()):
            continue
        try:
            if hasattr(db, "check_process"):
                db.check_process(pid)
            else:
                os.kill(pid, 0)
        except ProcessLookupError:
            db.execute("DELETE FROM waiting WHERE pid=?", (pid,))
            # Retain each cost reservation as an estimate. A failed process may have
            # already sent these requests. Pending writes still require verification.
            db.execute(
                """UPDATE events SET running=0, elapsed=MAX(0,?-started),
                   status=CASE status WHEN 'pending' THEN 'interrupted' ELSE status END
                   WHERE pid=? AND running=1""", (now, pid),
            )
        except PermissionError:
            pass
