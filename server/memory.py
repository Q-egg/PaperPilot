"""MySQL project memories and expiring Redis conversations."""
from contextlib import contextmanager
from functools import lru_cache
import json
import math
import time
from uuid import uuid4

from redis import Redis, WatchError, RedisError

from orchestra._quality import digest as scope_id
from orchestra.checkpoint import digest
from orchestra.memory import MemoryStore, _required
from orchestra.session import SessionMemory
from orchestra.reliability import degrade
from .config import settings
from .db import dumps, transaction, scoped_lock

_FIELDS = """memory_key AS `key`,body AS `text`,source,source_version,version,
             updated_at,expires_at,invalidated"""


@lru_cache(maxsize=1)
def redis_sessions():
    cfg = settings()
    return Redis(host=cfg.redis_host, port=cfg.redis_port, password=cfg.redis_password, db=1,
                 decode_responses=True, socket_connect_timeout=2, socket_timeout=3)


class SearchCache:
    @staticmethod
    def get(key):
        try:
            raw = redis_sessions().get("paper:literature:" + key)
            return json.loads(raw) if raw is not None else None
        except (ValueError, RedisError):
            degrade("unavailable", "redis", "search_cache_miss")
            return None

    @staticmethod
    def put(key, rows, ttl):
        try:
            redis_sessions().set("paper:literature:" + key, dumps(rows), ex=max(1, int(ttl)))
        except RedisError:
            degrade("unavailable", "redis", "search_cache_write_skipped")


class RedisSessions(SessionMemory):
    def __init__(self, user, project, *, ttl=86400, window=8):
        self.scope = scope_id(user, project)
        self.ttl, self.window = ttl, window

    def _key(self, thread):
        return "paper:session:" + self._id(thread)

    @staticmethod
    def _decode(raw):
        obj = json.loads(raw) if raw else {"version": 0, "turns": []}
        return obj["version"], obj["turns"]

    def read(self, thread):
        return self._decode(redis_sessions().get(self._key(thread)))

    def append(self, thread, turn, *, expected_version):
        key = self._key(thread)
        version = redis_sessions().incr("paper:session-revision")
        with redis_sessions().pipeline() as pipe:
            try:
                pipe.watch(key)
                prior, turns = self._decode(pipe.get(key))
                if prior != expected_version:
                    raise ValueError("会话已过期或有新回复，请刷新后重试。")
                pipe.multi()
                pipe.set(key, dumps({"version": version, "turns": (turns+[turn])[-self.window:]}), ex=self.ttl)
                pipe.execute()
            except WatchError:
                raise ValueError("会话已变化，请重新解析。") from None
        return version

    def clear(self, thread):
        version = redis_sessions().incr("paper:session-revision")
        redis_sessions().set(self._key(thread), dumps({"version": version, "turns": []}), ex=self.ttl)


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
