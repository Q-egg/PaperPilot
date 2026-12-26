"""Runtime configuration. The production database is always MySQL schema paper."""
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import os
import json
from urllib.parse import quote


@dataclass(frozen=True)
class Settings:
    root: Path
    models: Path
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str = field(repr=False)
    redis_host: str
    redis_port: int
    redis_password: str = field(repr=False)
    chroma_host: str
    chroma_port: int
    live: bool

    @property
    def broker(self):
        return f"redis://:{quote(self.redis_password, safe='')}@{self.redis_host}:{self.redis_port}/0"


@lru_cache(maxsize=1)
def settings():
    env = os.environ
    return Settings(
        Path(env.get("PAPER_STATE", ".service-state")).resolve(),
        Path(env.get("PAPER_MODELS", ".models/e5")).resolve(),
        env.get("PAPER_DB_HOST", "127.0.0.1"), int(env.get("PAPER_DB_PORT", "3306")),
        env.get("PAPER_DB_USER", "scholar"), env["PAPER_DB_PASSWORD"],
        env.get("PAPER_REDIS_HOST", "127.0.0.1"), int(env.get("PAPER_REDIS_PORT", "6379")),
        env["PAPER_REDIS_PASSWORD"], env.get("PAPER_CHROMA_HOST", "127.0.0.1"),
        int(env.get("PAPER_CHROMA_PORT", "8000")), env.get("PAPER_ALLOW_LIVE") == "1",
    )


def tokens():
    users = json.loads(os.getenv("PAPER_EXTRA_USERS") or "{}")
    if not isinstance(users, dict) or "local" in users:
        raise ValueError("PAPER_EXTRA_USERS needs a map of unique user ids to tokens")
    users["local"] = os.environ["PAPER_API_TOKEN"]
    if not all(isinstance(k, str) and k and len(k) <= 96 and isinstance(v, str) and v.isascii()
               and v.isalnum() and len(v) >= 24 for k, v in users.items()) or len(set(users.values())) != len(users):
        raise ValueError("Invalid or duplicate API token")
    return users
