"""Scoped diagnostics and optional, best-effort Langfuse OTLP/HTTP export."""
from __future__ import annotations

import atexit
import base64
import json
import logging
import math
import os
import sqlite3
import time
from collections import Counter
from contextlib import suppress
from queue import Full, Queue
from threading import Event, Lock, Thread
from urllib.parse import urlsplit

import requests

from research_core.runtime.receipts import recover_local_writes
from research_core.runtime.runtime_store import Scope, append, clear_abandoned, database, digest

_SERVICE = "paperpilot"
_TERMINAL = {"completed", "draft", "failed", "expired"}
_TRANSIENT = {"unavailable", "timeout", "throttled", "circuit_open", "invalid_output"}
_PUBLIC_EVENT = (
    "id", "parent", "node", "event", "started", "elapsed", "status", "kind",
    "provider", "model", "operation", "attempt", "tokens", "cost", "source", "retry_after",
    "call_id", "http_status",
)


def stats(root, task_id, user_id, project_id, *, detailed=True):
    """Resolve by all three identifiers. Never return another project's events."""
    scope = Scope(root, task_id, user_id, project_id, "workflow")
    trace = scope.trace
    if detailed:
        recover_local_writes(root, task_id, user_id, project_id)
    with database(root, write=False) as db:
        totals = dict(db.execute(
            """SELECT COUNT(*) AS attempts, COALESCE(SUM(cost),0) AS cost,
               COALESCE(SUM(tokens),0) AS tokens, COALESCE(SUM(attempt>1),0) AS retries,
               COALESCE(SUM(source='estimate'),0) AS estimated,
               COALESCE(SUM(source='unknown'),0) AS unpriced
               FROM events WHERE trace=? AND event='attempt'""", (trace,)
        ).fetchone())
        totals.update(cost=round(totals["cost"], 12), trace_id=trace)
        if not detailed:
            return totals
        events = [
            {key: row[key] for key in _PUBLIC_EVENT}
            for row in db.execute("SELECT * FROM detailed_events WHERE trace=? ORDER BY seq", (trace,))
        ]
        pending = [
            dict(row) for row in db.execute(
                """SELECT receipt,state,updated,node,provider,model,operation,started
                   FROM writes LEFT JOIN events ON events.id=writes.owner_attempt
                   WHERE writes.trace=? AND state!='committed'""", (trace,)
            )
        ]
    return {
        **totals,
        "degradations": [e for e in events if e["event"] == "degrade"],
        "pending_writes": pending, "events": events,
        "trace_export": next((e["status"] for e in reversed(events) if e["event"] == "export"), None),
    }


def _p95(durations):
    values = sorted(durations)
    return round(values[math.ceil(len(values) * 0.95) - 1] * 1000, 2) if values else 0.


def dashboard(root, user_id=None, project_id=None, window_seconds=3600):
    """One latest outcome per task. Waiting and cancelled tasks are not successes."""
    scope, params = [], []
    for key, value in [("owner", user_id), ("project", project_id)]:
        if value is not None:
            scope.append(key + "=?")
            params.append(digest(value))
    filters = " AND ".join(scope) or "1"
    now = time.time()
    with database(root) as db:
        clear_abandoned(db, now)
        queue = db.execute(f"SELECT COUNT(*) FROM waiting WHERE {filters}", params).fetchone()[0]
        rows = db.execute(
            f"SELECT * FROM events WHERE {filters} AND started + elapsed >= ? ORDER BY seq",
            [*params, now - window_seconds],
        ).fetchall()
        # A resumed task includes all previous active work, even if an approval
        # spanned the reporting window. No idle interval between runs is charged.
        elapsed = dict(db.execute(
            f"""SELECT trace,SUM(elapsed) FROM events WHERE event='workflow' AND trace IN
                (SELECT trace FROM events WHERE {filters} AND event='workflow'
                 AND started + elapsed >= ?) GROUP BY trace""",
            [*params, now - window_seconds],
        ))
    outcomes = {}
    degradation = set()
    attempts = []
    streak = Counter()
    for row in rows:
        trace = row["trace"]
        if row["event"] == "workflow":
            outcomes[trace] = row
        elif row["event"] == "degrade":
            degradation.add(trace)
        elif row["event"] == "attempt" and row["status"] != "pending":
            attempts.append(row)
            key = (row["kind"], row["provider"], row["model"], row["operation"])
            streak[key] = streak[key] + 1 if row["status"] in _TRANSIENT else 0
    terminal = [r for r in outcomes.values() if r["status"] in _TERMINAL]
    count = len(terminal)
    success = sum(r["status"] == "completed" for r in terminal)
    degraded = sum(r["trace"] in degradation or r["status"] == "draft" for r in terminal)
    alerts = [
        f"{'/'.join(filter(None, key))} 已连续异常 {n} 次，请检查依赖状态和配额。"
        for key, n in streak.items() if n >= 3
    ]
    export = next((row["status"] for row in reversed(rows) if row["event"] == "export"), None)
    if export == "authentication":
        alerts.append("Langfuse 鉴权失败，请核对项目、凭据和认证方式。本地记录仍可查询。")
    elif export and export != "ok":
        alerts.append(f"Langfuse 追踪未完整送达 ({export})，请检查配置和服务。")
    latest = sorted(terminal, key=lambda r: r["seq"])[-3:]
    if len(latest) == 3 and all(r["status"] != "completed" for r in latest):
        alerts.append("最近三个已结束任务均未成功定稿，请检查失败与降级原因。")
    return {
        "tasks": count, "completed": success,
        "success_rate": success / count if count else 0.,
        "p95_ms": _p95(elapsed[r["trace"]] for r in terminal),
        "attempt_p95_ms": _p95(r["elapsed"] for r in attempts),
        "queue_length": queue,
        "throttles": sum(r["event"] == "throttle" for r in rows),
        "circuits_opened": sum(r["event"] == "circuit" and r["status"] == "open" for r in rows),
        "degradation_rate": degraded / count if count else 0.,
        "drafts": sum(r["status"] == "draft" for r in terminal),
        "alerts": alerts, "trace_export": export,
    }


def _span(row, root_id, ids):
    event, status = row["event"], row["status"]
    observation = {"node": "agent", "workflow": "chain"}.get(event, "event")
    if event == "attempt":
        observation = {"model": "generation", "image": "generation",
                       "search": "retriever"}.get(row["kind"], "tool")
    name = {"workflow": _SERVICE, "node": row["node"]}.get(event)
    if not name:
        name = ".".join(filter(None, (event, row["provider"], row["operation"])))
    # Explicit allowlist. Never ship arbitrary input/output, headers or raw exceptions.
    prefix = "langfuse.observation."
    attributes = {
        prefix + "type": observation,
        "langfuse.trace.name": _SERVICE,
        "langfuse.trace.metadata.task": row["trace"],
    }
    for label in ("status", "node", "kind", "provider", "operation", "model", "attempt",
                  "source", "retry_after", "http_status", "call_id"):
        if row[label] not in (None, "", 0):
            attributes[prefix + "metadata." + label] = str(row[label])
    if observation == "generation":
        if row["model"]:
            attributes[prefix + "model.name"] = row["model"]
        attributes[prefix + "usage_details"] = json.dumps({"total": row["tokens"]})
        if row["source"] != "unknown":
            attributes[prefix + "cost_details"] = json.dumps({"total": row["cost"]})
    if event == "attempt":
        attributes[prefix + "metadata.retries"] = str(row["attempt"] - 1)
        attributes[prefix + "metadata.tokens"] = str(row["tokens"])
        if row["source"] != "unknown":
            attributes[prefix + "metadata.cost"] = str(row["cost"])
    failed = status in _TRANSIENT | {"failed", "expired", "unauthorized", "authentication",
                                      "forbidden", "invalid_request", "invalid_response",
                                      "deadline", "budget", "uncertain_write", "interrupted"}
    span = {
        "traceId": row["trace"], "spanId": row["id"], "name": name,
        "startTimeUnixNano": str(int(row["started"] * 1e9)),
        "endTimeUnixNano": str(int((row["started"] + row["elapsed"]) * 1e9)),
        "attributes": [{"key": key, "value": {"stringValue": val}}
                       for key, val in attributes.items()],
        "status": {"code": 2 if failed else 1},
    }
    if row["id"] != root_id:
        # Interrupted processes can leave attempts without a completed parent.
        span["parentSpanId"] = row["parent"] if row["parent"] in ids else root_id
    return span


def _settings():
    host = (os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or "").strip().rstrip("/")
    project = os.getenv("LANGFUSE_PROJECT_ID")
    public = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret = os.getenv("LANGFUSE_SECRET_KEY")
    if os.getenv("LANGFUSE_TRACING_ENABLED", "").lower() in {"false", "0"} or not any(
            (host, project, public, secret)):
        return None
    if not (host and (project or public) and secret):
        return "invalid_config"
    try:
        parsed = urlsplit(host)
        if (not parsed.hostname or parsed.username or parsed.query or parsed.fragment
                or not (parsed.scheme == "https" or
                        (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")))):
            return "invalid_config"
    except ValueError:
        return "invalid_config"
    if project:
        headers = {"Authorization": "Bearer " + secret, "langfuse-project-id": project,
                   "x-langfuse-ingestion-version": "4"}
    else:
        encoded = base64.b64encode(f"{public}:{secret}".encode()).decode("ascii")
        headers = {"Authorization": "Basic " + encoded}
    return host + "/api/public/otel/v1/traces", headers


# Export runs only after a workflow outcome has been committed. A slow endpoint
# cannot delay writing or grow an unbounded queue. Local history is authoritative.
_outbox = Queue(maxsize=16)
_guard = Lock()
_worker = None


def _export_status(scope, status):
    with suppress(OSError, sqlite3.Error):
        with database(scope.root) as db:
            append(db, scope, "export", status)


def _send():
    while True:
        item = _outbox.get()
        if isinstance(item, Event):
            item.set()
            _outbox.task_done()
            continue
        url, headers, rows, root_id, scope = item
        status = "ok"
        try:
            ids = {row["id"] for row in rows}
            for i in range(0, len(rows), 128):
                spans = [_span(row, root_id, ids) for row in rows[i:i + 128]]
                payload = {"resourceSpans": [{
                    "resource": {"attributes": [
                        {"key": "service.name", "value": {"stringValue": _SERVICE}},
                    ]},
                    "scopeSpans": [{"scope": {"name": _SERVICE}, "spans": spans}],
                }]}
                response = requests.post(url, json=payload, headers=headers, timeout=(0.5, 1),
                                         allow_redirects=False)
                if not 200 <= response.status_code < 300:
                    status = "authentication" if response.status_code in (401, 403) else "rejected"
                    break
                if response.content:
                    ack = response.json()
                    if int(ack.get("partialSuccess", {}).get("rejectedSpans", 0)):
                        status = "partial"
                        break
        except Exception as exc:
            logging.getLogger(__name__).warning("Langfuse export failed (%s)", type(exc).__name__)
            # This diagnostic sink has no business credentials or workflow side effects.
            # No exception message is logged, because some clients include request headers.
            status = "unavailable"
        finally:
            _export_status(scope, status)
            _outbox.task_done()


def flush_traces(timeout=2.) -> bool:
    """Bounded handoff for short-lived CLI processes or local collector tests."""
    if not _worker:
        return True
    barrier = Event()
    try:
        _outbox.put_nowait(barrier)
    except Full:
        return False
    return barrier.wait(timeout)


def _enqueue(settings, rows, root_id, scope):
    global _worker
    with _guard:
        if _worker is None or not _worker.is_alive():
            _worker = Thread(target=_send, daemon=True, name="langfuse-export")
            _worker.start()
            atexit.register(flush_traces, 1.5)
    try:
        _outbox.put_nowait((*settings, rows, root_id, scope))
    except Full:
        _export_status(scope, "queue_full")


def record_outcome(root, task_id, user_id, project_id, status, elapsed):
    scope = Scope(root, task_id, user_id, project_id, "workflow")
    elapsed = max(0., elapsed)
    settings = _settings()
    with database(root) as db:
        clear_abandoned(db, time.time())
        root_id = append(db, scope, "workflow", status, started=time.time() - elapsed,
                         elapsed=elapsed)
        if settings == "invalid_config":
            append(db, scope, "export", "invalid_config")
        elif settings:
            rows = db.execute(
                """SELECT * FROM detailed_events WHERE trace=? AND event!='export' AND seq > (
                    SELECT COALESCE(MAX(seq),0) FROM events
                    WHERE trace=? AND event='workflow' AND id!=?
                ) ORDER BY seq DESC""", (scope.trace, scope.trace, root_id),
            ).fetchall()
    if isinstance(settings, tuple):
        _enqueue(settings, rows, root_id, scope)
