"""Persist provider circuit state inside the admission transaction."""

from research_core.common.exceptions import GatewayError

from .runtime_store import append


def probe(db, target, now):
    breaker = db.execute("SELECT * FROM breakers WHERE target=?", (target.key,)).fetchone()
    if not breaker or not breaker["opened_until"]:
        return False
    if now < breaker["opened_until"]:
        raise GatewayError("circuit_open", breaker["opened_until"] - now)
    # A process that died during a probe must not block the provider indefinitely.
    if (
        breaker["probe"]
        and db.execute("SELECT 1 FROM events WHERE id=? AND running=1", (breaker["probe"],)).fetchone()
    ):
        raise GatewayError("circuit_open", 1.0)
    return True


def update_breaker(db, scope, target, limits, ticket, status, now):
    row = db.execute("SELECT * FROM breakers WHERE target=?", (target.key,)).fetchone()
    if row and row["opened_until"]:
        if row["probe"] != ticket:
            return
        if status == "ok":
            db.execute(
                "UPDATE breakers SET opened_until=0,probe='',closed_at=? WHERE target=?",
                (now, target.key),
            )
            append(db, scope, "circuit", "closed", target)
            return
    else:
        completed, failed = db.execute(
            """SELECT COUNT(*),SUM(status IN ('timeout','unavailable','invalid_output'))
               FROM events WHERE event='attempt' AND kind=? AND provider=? AND model=? AND operation=?
               AND status NOT IN ('pending','interrupted','cancelled','deadline','budget')
               AND started>=? AND started + elapsed >= ?""",
            (
                target.kind,
                target.provider,
                target.model,
                target.operation,
                row["closed_at"] if row else 0.0,
                now - limits.window,
            ),
        ).fetchone()
        if completed < limits.min_samples or failed / completed < limits.failure_ratio:
            return
    db.execute("REPLACE INTO breakers VALUES(?,?,'',0)", (target.key, now + limits.cooldown))
    append(db, scope, "circuit", "open", target, retry_after=limits.cooldown)
