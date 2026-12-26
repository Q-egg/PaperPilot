"""Compute the next eligible request time per user and provider."""

from research_core.common.exceptions import GatewayError


def _rate_wait(rows, now, rpm, tpm, tokens):
    """Rows are ordered by admission time. Return the first possible reset."""
    recent = [row for row in rows if row["started"] > now - 60]
    wait = 0.0
    if rpm and len(recent) >= rpm:
        wait = recent[-rpm]["started"] + 60 - now
    if tpm:
        if tokens > tpm:
            raise GatewayError("throttled", 60.0)
        excess = sum(row["tokens"] for row in recent) + tokens - tpm
        for row in recent:
            if excess <= 0:
                break
            wait = max(wait, row["started"] + 60 - now)
            excess -= row["tokens"]
    return wait


def rate_delay(db, scope, target, limits, tokens, now):
    rows = db.execute(
        """SELECT owner,started,tokens,running FROM events
           WHERE kind=? AND provider=? AND event='attempt'
           AND (running=1 OR started>?) ORDER BY started""",
        (target.kind, target.provider, now - max(60.0, limits.interval)),
    ).fetchall()
    owner = scope.owner
    personal = [row for row in rows if row["owner"] == owner]
    full = (
        sum(row["running"] for row in rows) >= limits.concurrency
        or sum(row["running"] for row in personal) >= limits.user_concurrency
    )
    cooldown = db.execute(
        "SELECT ready FROM cooldowns WHERE kind=? AND provider=?", (target.kind, target.provider)
    ).fetchone()
    return max(
        0.05 if full else 0.0,
        _rate_wait(rows, now, limits.rpm, limits.tpm, tokens),
        _rate_wait(personal, now, limits.user_rpm, limits.user_tpm, tokens),
        cooldown[0] - now if cooldown else 0.0,
        rows[-1]["started"] + limits.interval - now if rows else 0.0,
    )
