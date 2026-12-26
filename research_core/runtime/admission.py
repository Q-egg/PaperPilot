"""Atomic quota, retry-budget, and circuit decisions shared by worker processes."""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, replace
from secrets import token_hex

from research_core.common.exceptions import GatewayError

from .circuit_breaker import probe as should_probe
from .circuit_breaker import update_breaker
from .rate_limiter import rate_delay
from .runtime_store import Scope, Target, append, clear_abandoned, database


def config(key: str) -> dict:
    try:
        data = json.loads(os.environ.get(key) or "{}")
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise GatewayError("invalid_request")


@dataclass(frozen=True)
class Limits:
    concurrency: int = 4
    user_concurrency: int = 2
    rpm: int = 120
    user_rpm: int = 60
    tpm: int = 2_000_000
    user_tpm: int = 1_000_000
    queue: int = 32
    user_queue: int = 8
    queue_timeout: float = 10.
    timeout: float = 60.
    interval: float = 0.
    attempts: int = 3
    backoff: float = .5
    window: float = 60.
    min_samples: int = 10
    failure_ratio: float = .5
    cooldown: float = 30.

    @classmethod
    def for_target(cls, target: Target) -> Limits:
        profiles = config("ORCHESTRA_LIMITS_JSON")
        defaults = {
            "model": cls(timeout=240.),
            "image": cls(concurrency=2, user_concurrency=1, timeout=240.),
            "search": cls(timeout=16., rpm=180, user_rpm=90),
            "database": cls(concurrency=8, user_concurrency=4, timeout=5., rpm=1200, user_rpm=600),
            "tool": cls(timeout=120., attempts=1),
        }
        try:
            limits = defaults[target.kind]
            for key in (target.kind, f"{target.kind}/{target.provider}"):
                limits = replace(limits, **profiles.get(key, {}))
            for attr, value in vars(limits).items():
                if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                        or (type(getattr(cls, attr)) is int and type(value) is not int)):
                    raise ValueError
            if (not 1 <= limits.attempts <= 3 or not 0 < limits.failure_ratio <= 1
                    or min(limits.timeout, limits.window, limits.min_samples, limits.cooldown,
                           limits.concurrency, limits.user_concurrency) <= 0):
                raise ValueError
            return limits
        except (TypeError, KeyError, ValueError):
            raise GatewayError("invalid_request") from None


@dataclass(frozen=True)
class Charge:
    tokens: int = 0
    cost: float = 0.
    source: str = "measured"

    def __post_init__(self):
        if (type(self.tokens) is not int or self.tokens < 0 or self.tokens > 2**63-1
                or type(self.cost) not in (int, float) or not math.isfinite(self.cost)
                or self.cost < 0 or self.source not in ("estimate", "measured", "unknown")):
            raise GatewayError("invalid_request")


def check(scope: Scope):
    if scope.deadline is not None and time.monotonic() >= scope.deadline:
        raise GatewayError("deadline")
    if scope.cancelled and scope.cancelled():
        raise GatewayError("cancelled")


def pause(scope: Scope, seconds: float):
    until = time.monotonic() + seconds
    if scope.deadline is not None and until >= scope.deadline:
        raise GatewayError("deadline")
    while True:
        check(scope)
        left = until - time.monotonic()
        if left <= 0:
            return
        time.sleep(min(.05, left))


def _budget(db, scope, charge):
    if scope.max_cost is None:
        return
    if not math.isfinite(scope.max_cost) or charge.source == "unknown":
        raise GatewayError("budget")
    used, unknown = db.execute(
        """SELECT COALESCE(SUM(cost),0), COALESCE(SUM(source='unknown'),0)
           FROM events WHERE trace=? AND event='attempt'""", (scope.trace,),
    ).fetchone()
    if used + charge.cost > scope.max_cost + 1e-12 or (unknown and charge.cost):
        raise GatewayError("budget")


def acquire(scope: Scope, target: Target, limits: Limits, attempt: int,
            charge: Charge, receipt: str | None, call_id: str):
    """One short transaction per decision. Never sleep with a slot or DB lock."""
    ticket = token_hex(8)
    expires = time.monotonic() + limits.queue_timeout
    waiting = False
    try:
        while True:
            check(scope)
            with database(scope.root) as db:
                # A lock acquisition may have consumed the remaining task budget.
                check(scope)
                now = time.time()
                clear_abandoned(db, now)
                if receipt and db.execute("SELECT 1 FROM writes WHERE receipt=?", (receipt,)).fetchone():
                    raise GatewayError("uncertain_write")
                _budget(db, scope, charge)
                probe = should_probe(db, target, now)
                delay = rate_delay(db, scope, target, limits, charge.tokens, now)
                left = expires - time.monotonic()
                if waiting and left <= 0:
                    raise GatewayError("throttled", delay or .05)
                if delay <= 0:
                    if waiting:
                        db.execute("DELETE FROM waiting WHERE id=?", (ticket,))
                        waiting = False
                    if probe:
                        db.execute("UPDATE breakers SET probe=? WHERE target=?", (ticket, target.key))
                        append(db, scope, "circuit", "half_open", target)
                    if receipt:
                        db.execute("INSERT INTO writes VALUES(?,?, 'pending',?, NULL,?)",
                                   (receipt, scope.trace, ticket, now))
                    append(db, scope, "attempt", "pending", target, span=ticket, attempt=attempt,
                           started=now, running=True, cost=charge.cost, tokens=charge.tokens,
                           source=charge.source)
                    db.execute("INSERT INTO attempts(event_id,call_id) VALUES(?,?)", (ticket, call_id))
                    return ticket
                if left <= 0:
                    raise GatewayError("throttled", delay)
                if not waiting:
                    count, personal = db.execute(
                        """SELECT COUNT(*), COALESCE(SUM(owner=?),0) FROM waiting
                           WHERE kind=? AND provider=?""",
                        (scope.owner, target.kind, target.provider),
                    ).fetchone()
                    if count >= limits.queue or personal >= limits.user_queue:
                        raise GatewayError("throttled", delay)
                    db.execute("INSERT INTO waiting VALUES(?,?,?,?,?,?,?,?)",
                               (ticket, scope.trace, scope.owner, scope.project, target.kind,
                                target.provider, getattr(db, "process_id", os.getpid()), now + left))
                    append(db, scope, "throttle", "queued", target, retry_after=delay)
                    waiting = True
            pause(scope, min(.05, delay, left))
    finally:
        if waiting:
            with database(scope.root) as db:
                db.execute("DELETE FROM waiting WHERE id=?", (ticket,))


def finish(scope, target, limits, ticket, status, elapsed, charge, retry_after, *,
           running=False, http_status=None):
    with database(scope.root) as db:
        now = time.time()
        db.execute(
            """UPDATE events SET status=?,elapsed=?,tokens=?,cost=?,source=?,retry_after=?,running=?
               WHERE id=?""",
            (status, elapsed, charge.tokens, charge.cost, charge.source, retry_after, int(running), ticket),
        )
        if http_status is not None:
            db.execute("UPDATE attempts SET http_status=? WHERE event_id=?", (http_status, ticket))
        if status == "throttled":
            append(db, scope, "throttle", "upstream", target, retry_after=retry_after)
            prior = db.execute("SELECT ready FROM cooldowns WHERE kind=? AND provider=?",
                               (target.kind, target.provider)).fetchone()
            ready = max(prior[0] if prior else 0., now + (retry_after or 0.))
            db.execute("REPLACE INTO cooldowns VALUES(?,?,?)", (target.kind, target.provider, ready))
        update_breaker(db, scope, target, limits, ticket, status, now)
