"""Versioned long-term project memory in MySQL."""
import math
import time
from contextlib import contextmanager
from uuid import uuid4

from research_core.common.hash_utils import digest
from research_core.common.hash_utils import scope_digest as scope_id
from research_core.memory import MemoryStore
from research_core.memory.context_builder import _required

from .mysql_repository import scoped_lock, transaction

_FIELDS = """memory_key AS `key`,body AS `text`,source,source_version,version,
             updated_at,expires_at,invalidated"""


class MySQLMemory(MemoryStore):
    def __init__(self, root, user, project):
        self.scope = scope_id(user, project)
        # Only a ContextVar scope marker. This path is never opened.
        self.path = root / "mysql" / self.scope
        self._configure(time.time, None, None)

    def _all(self, db, include_inactive=False):
        db.execute(f"""SELECT {_FIELDS} FROM paper_memories WHERE scope=%s
                       ORDER BY updated_at DESC,memory_key""", (self.scope,))
        return [entry for entry in map(self._entry, db.fetchall()) if include_inactive or entry["active"]]

    def list(self, *, include_inactive=False):
        with transaction() as db:
            return self._all(db, include_inactive)

    @contextmanager
    def publication(self, version):
        with transaction() as db:
            scoped_lock(db, self.scope)
            yield digest(self._all(db)) == version

    def _get(self, db, key):
        db.execute(f"SELECT {_FIELDS} FROM paper_memories WHERE scope=%s AND memory_key=%s",
                   (self.scope, key))
        row = db.fetchone()
        return self._entry(row) if row else None

    def remember(self, text, source, *, key=None, expires_at=None, source_version=None):
        key = uuid4().hex if key is None else _required(key, "key")
        _required(text, "text")
        _required(source, "source")
        if expires_at is not None and not math.isfinite(expires_at):
            raise ValueError("失效时间无效。")
        with transaction() as db:
            scoped_lock(db, self.scope)
            if self._get(db, key):
                raise ValueError("记忆键已存在，请指定版本修改。")
            db.execute("""INSERT INTO paper_memories
                (scope,memory_key,body,source,source_version,version,updated_at,expires_at)
                VALUES (%s,%s,%s,%s,%s,1,%s,%s)""",
                       (self.scope, key, text, source, source_version, self.clock(), expires_at))
            return self._get(db, key)

    def correct(self, key, text, source, *, expected_version=None, source_version=None):
        _required(text, "text")
        _required(source, "source")
        with transaction() as db:
            scoped_lock(db, self.scope)
            old = self._get(db, key)
            if not old:
                raise KeyError(key)
            if expected_version is not None and old["version"] != expected_version:
                raise ValueError("记忆已更新，请重新读取。")
            if source_version is None and source == old["source"]:
                source_version = old["source_version"]
            db.execute("""UPDATE paper_memories SET body=%s,source=%s,source_version=%s,
                updated_at=%s,version=version+1,invalidated=0 WHERE scope=%s AND memory_key=%s""",
                       (text, source, source_version, self.clock(), self.scope, key))
            return self._get(db, key)

    def delete(self, key, *, expected_version=None):
        with transaction() as db:
            scoped_lock(db, self.scope)
            db.execute("""DELETE FROM paper_memories WHERE scope=%s AND memory_key=%s
                       AND (%s IS NULL OR version=%s)""", (self.scope, key, expected_version, expected_version))
            return db.rowcount > 0

    def invalidate(self, source, source_version):
        with transaction() as db:
            scoped_lock(db, self.scope)
            db.execute("""UPDATE paper_memories SET version=version+1,invalidated=1 WHERE scope=%s
                       AND source=%s AND NOT (source_version <=> %s) AND invalidated=0""",
                       (self.scope, source, source_version))
            return db.rowcount
