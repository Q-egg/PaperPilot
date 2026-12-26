"""Short-lived sessions and project-scoped literature cache."""

import json
from functools import lru_cache

from redis import Redis, RedisError, WatchError

from research_core.common.hash_utils import scope_digest as scope_id
from research_core.memory.short_term_memory import SessionMemory
from research_core.runtime.reliability import degrade
from server.config import settings

from .mysql_repository import dumps


@lru_cache(maxsize=1)
def redis_sessions():
    cfg = settings()
    return Redis(
        host=cfg.redis_host,
        port=cfg.redis_port,
        password=cfg.redis_password,
        db=1,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=3,
    )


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
                pipe.set(
                    key,
                    dumps({"version": version, "turns": (turns + [turn])[-self.window :]}),
                    ex=self.ttl,
                )
                pipe.execute()
            except WatchError:
                raise ValueError("会话已变化，请重新解析。") from None
        return version

    def clear(self, thread):
        version = redis_sessions().incr("paper:session-revision")
        redis_sessions().set(self._key(thread), dumps({"version": version, "turns": []}), ex=self.ttl)
