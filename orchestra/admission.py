"""Atomic quota, retry-budget, and circuit decisions shared by worker processes."""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
import math
import os
from secrets import token_hex
import time

from .runtime_store import Scope, Target, append, clear_abandoned, database


_MESSAGES = {
    "cancelled": "任务已取消，已停止后续调用。",
    "deadline": "节点或任务时间已用尽，请检查超时配置后继续。",
    "budget": "可用费用不足或缺少模型单价，请检查预算与单价。",
    "uncertain_write": "写入结果未确认，已暂停重发。请核对服务商记录和本地回执。",
    "authentication": "鉴权失败，请检查密钥、地域和模型权限。",
    "invalid_request": "参数或配置无效，请核对输入、接口及模型设置。",
    "throttled": "调用受限，请稍后重试。",
    "circuit_open": "依赖熔断中，请等待冷却和探测。",
    "timeout": "依赖调用超时，请检查服务状态。",
    "unavailable": "外部服务暂不可用，已保留进度。",
    "invalid_response": "返回内容未通过格式校验，请检查服务输出。",
    "invalid_output": "模型返回内容未通过结构或约束校验。",
    "forbidden": "当前工具无访问此资源的权限，请核对授权范围。",
}


class GatewayError(RuntimeError):
    """No raw upstream exception, body, or credentials in public errors."""

    def __init__(self, code: str, retry_after: float | None = None, *, http_status=None):
        if (type(retry_after) not in (int, float) or not math.isfinite(retry_after)
                or retry_after < 0):
            retry_after = None
        self.http_status = http_status if type(http_status) is int and 100 <= http_status < 600 else None
        self.code = code if code in _MESSAGES else "invalid_response"
        self.retry_after = retry_after
        delay = f"预计 {math.ceil(retry_after)} 秒后可重试。" if retry_after else ""
        super().__init__(_MESSAGES[self.code] + delay)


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


def _probe(db, target, now):
    breaker = db.execute("SELECT * FROM breakers WHERE target=?", (target.key,)).fetchone()
    if not breaker or not breaker["opened_until"]:
        return False
    if now < breaker["opened_until"]:
        raise GatewayError("circuit_open", breaker["opened_until"] - now)
    # A process that died during a probe must not block the provider indefinitely.
    if breaker["probe"] and db.execute(
        "SELECT 1 FROM events WHERE id=? AND running=1", (breaker["probe"],)
    ).fetchone():
        raise GatewayError("circuit_open", 1.)
    return True


def _rate_wait(rows, now, rpm, tpm, tokens):
    """Rows are ordered by admission time. Return the first possible reset."""
    recent = [row for row in rows if row["started"] > now - 60]
    wait = 0.
    if rpm and len(recent) >= rpm:
        wait = recent[-rpm]["started"] + 60 - now
    if tpm:
        if tokens > tpm:
            raise GatewayError("throttled", 60.)
        excess = sum(row["tokens"] for row in recent) + tokens - tpm
        for row in recent:
            if excess <= 0:
                break
            wait = max(wait, row["started"] + 60 - now)
            excess -= row["tokens"]
    return wait


def _delay(db, scope, target, limits, tokens, now):
    rows = db.execute(
        """SELECT owner,started,tokens,running FROM events
           WHERE kind=? AND provider=? AND event='attempt'
           AND (running=1 OR started>?) ORDER BY started""",
        (target.kind, target.provider, now - max(60., limits.interval)),
    ).fetchall()
    owner = scope.owner
    personal = [row for row in rows if row["owner"] == owner]
    full = (sum(row["running"] for row in rows) >= limits.concurrency
            or sum(row["running"] for row in personal) >= limits.user_concurrency)
    cooldown = db.execute("SELECT ready FROM cooldowns WHERE kind=? AND provider=?",
                          (target.kind, target.provider)).fetchone()
    return max(
        .05 if full else 0.,
        _rate_wait(rows, now, limits.rpm, limits.tpm, tokens),
        _rate_wait(personal, now, limits.user_rpm, limits.user_tpm, tokens),
        cooldown[0] - now if cooldown else 0.,
        rows[-1]["started"] + limits.interval - now if rows else 0.,
    )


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
                probe = _probe(db, target, now)
                delay = _delay(db, scope, target, limits, charge.tokens, now)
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


def _update_breaker(db, scope, target, limits, ticket, status, now):
    row = db.execute("SELECT * FROM breakers WHERE target=?", (target.key,)).fetchone()
    if row and row["opened_until"]:
        if row["probe"] != ticket:
            return
        if status == "ok":
            db.execute("UPDATE breakers SET opened_until=0,probe='',closed_at=? WHERE target=?",
                       (now, target.key))
            append(db, scope, "circuit", "closed", target)
            return
    else:
        completed, failed = db.execute(
            """SELECT COUNT(*),SUM(status IN ('timeout','unavailable','invalid_output'))
               FROM events WHERE event='attempt' AND kind=? AND provider=? AND model=? AND operation=?
               AND status NOT IN ('pending','interrupted','cancelled','deadline','budget')
               AND started>=? AND started + elapsed >= ?""",
            (target.kind, target.provider, target.model, target.operation,
             row["closed_at"] if row else 0., now - limits.window),
        ).fetchone()
        if completed < limits.min_samples or failed / completed < limits.failure_ratio:
            return
    db.execute("REPLACE INTO breakers VALUES(?,?,'',0)", (target.key, now + limits.cooldown))
    append(db, scope, "circuit", "open", target, retry_after=limits.cooldown)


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
        _update_breaker(db, scope, target, limits, ticket, status, now)
