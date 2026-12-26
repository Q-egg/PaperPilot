"""One rate gate and persistent response cache per public literature service."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from xml.etree.ElementTree import ParseError

import requests

from research_core.common.file_utils import try_lock
from research_core.llm.model_config import setting
from research_core.runtime.admission import pause
from research_core.runtime.reliability import (
    GatewayError,
    call,
    check_http,
    current_scope,
    degrade,
    request_timeout,
)
from research_core.runtime.runtime_store import digest, search_cache

INTERVALS = {"arxiv": 3.1, "openalex": 0.5, "dblp": 1.1, "crossref": 1.1, "s2": 1.1}
DEFAULT_DIR = Path(__file__).resolve().parents[2] / ".cache" / "literature"


class SearchError(RuntimeError):
    """Sanitized provider error without request URL or credentials."""


class PendingActivation(SearchError):
    """The provider explicitly allows anonymous use pending email confirmation."""


def retry_delay(value, now):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        try:
            return max(1, parsedate_to_datetime(value).timestamp() - now)
        except (TypeError, ValueError, OverflowError):
            return 60


class LiteratureHTTP:
    """Cache only parsed public records. Serialize cache misses across threads and processes.

    Each provider has its own database, so waiting for arXiv never blocks OpenAlex.
    An immediate transaction coalesces concurrent misses including batch CLI workers.
    """

    def __init__(self, directory=None, ttl=None, clock=time.time, sleep=time.sleep):
        self.explicit_dir = directory or setting("LITERATURE_CACHE_DIR")
        self.directory = Path(self.explicit_dir or DEFAULT_DIR)
        self.ttl = ttl if ttl is not None else 3600 * float(setting("LITERATURE_CACHE_TTL_HOURS") or 24)
        self.clock, self.sleep = clock, sleep

    def fetch(self, service, url, params, parse, *, headers=None, missing_ok=False):
        # API keys are passed only as headers, never included in keys or cached data.
        interval = INTERVALS[service]
        signature = json.dumps([url, params], sort_keys=True, ensure_ascii=False)
        key = hashlib.sha256(signature.encode()).hexdigest()
        if scope := current_scope():
            return self._managed(scope, service, url, params, parse, headers, missing_ok, key)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.directory / f"{service}.sqlite", timeout=60)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS cache (id TEXT PRIMARY KEY, expires REAL, payload TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS gate (id INTEGER PRIMARY KEY, ready REAL, cooldown REAL)")
            now = self.clock()
            db.execute("DELETE FROM cache WHERE expires <= ?", (now,))
            hit = db.execute("SELECT payload FROM cache WHERE id=?", (key,)).fetchone()
            if hit and self.ttl > 0:
                db.commit()
                return json.loads(hit[0])
            ready, cooldown = db.execute("SELECT ready, cooldown FROM gate WHERE id=1").fetchone() or (0, 0)
            if cooldown > now:
                db.commit()
                raise SearchError(f"{service}: cooling down for {int(cooldown-now)+1}s")
            if ready > now:
                self.sleep(ready - now)
            started = self.clock()
            pause = 0
            error = None
            try:
                response = requests.get(
                    url, params=params, headers={"User-Agent": "PaperPilot/1.0", **(headers or {})},
                    timeout=(4, 12), allow_redirects=False,
                )
                status = response.status_code
                if (service == "openalex" and status == 403 and headers
                        and response.json().get("code") == "key_not_activated"):
                    error = "pending activation"
                elif status == 200:
                    rows = parse(response)
                elif missing_ok and status == 404:
                    rows = []
                else:
                    if status == 429:
                        pause = retry_delay(response.headers.get("Retry-After"), self.clock())
                    elif status not in (400, 404, 422):
                        pause = 90
                    error = f"HTTP {status}"
            except (requests.RequestException, ValueError, KeyError, AttributeError,
                    IndexError, TypeError, ParseError, OverflowError) as exc:
                error, pause = type(exc).__name__, 60
            now = self.clock()
            db.execute("REPLACE INTO gate VALUES(1,?,?)",
                       (max(started + interval, now), now + pause))
            if not error and self.ttl > 0:
                lifetime = self.ttl if rows else min(self.ttl, 300)
                db.execute("REPLACE INTO cache VALUES(?,?,?)", (key, now + lifetime, json.dumps(rows)))
            db.commit()
            if error == "pending activation":
                raise PendingActivation(service)
            if error:
                raise SearchError(f"{service}: {error}")
            return rows

    def _managed(self, scope, service, url, params, parse, headers, missing_ok, key):
        """Read an isolated cache before admission, including during provider outages.

        A bounded set of striped file locks combines simultaneous identical misses.
        Backoff and network calls never hold a SQLite transaction or a provider slot
        reserved by the cache.
        """
        root = Path(self.explicit_dir or scope.root / ".service" / "literature")
        directory = root / digest(scope.user_id, scope.project_id)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / f"{service}.sqlite"
        cache = search_cache(scope.root)
        cache_key = digest(scope.user_id, scope.project_id, service, key)
        while (lock := try_lock(directory / f"{service}-{key[:2]}.lock")) is None:
            pause(scope, .025)
        with lock:
            if cache:
                payload = cache.get(cache_key) if self.ttl > 0 else None
                if payload is not None:
                    return payload
            else:
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS cache (id TEXT PRIMARY KEY, expires REAL, payload TEXT)")
                    db.execute("DELETE FROM cache WHERE expires <= ?", (self.clock(),))
                    hit = db.execute("SELECT payload FROM cache WHERE id=?", (key,)).fetchone()
                    if hit and self.ttl > 0:
                        return json.loads(hit[0])

            pending = False

            def invoke():
                nonlocal pending
                response = requests.get(
                    url, params=params, headers={"User-Agent": "PaperPilot/1.0", **(headers or {})},
                    timeout=(request_timeout(4), request_timeout(12)), allow_redirects=False,
                )
                if service == "openalex" and response.status_code == 403 and headers:
                    pending = response.json().get("code") == "key_not_activated"
                if missing_ok and response.status_code == 404:
                    return []
                check_http(response)
                if response.status_code != 200:
                    raise GatewayError("invalid_response")
                return parse(response)

            try:
                rows = call(
                    "search", service, "lookup" if missing_ok else "search", invoke,
                    minimum_interval=INTERVALS[service], single_connection=service == "arxiv",
                )
            except GatewayError as exc:
                if exc.code in {"cancelled", "deadline", "budget"}:
                    raise
                if pending:
                    raise PendingActivation(service) from None
                degrade(exc.code, service, "other_sources")
                raise SearchError(f"{service}: {exc}") from None
            if self.ttl > 0:
                lifetime = self.ttl if rows else min(self.ttl, 300)
                if cache:
                    cache.put(cache_key, rows, lifetime)
                else:
                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute("REPLACE INTO cache VALUES(?,?,?)",
                                   (key, self.clock() + lifetime, json.dumps(rows)))
            return rows
