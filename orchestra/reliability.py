"""Single external-call boundary used by model, image, search, DB and MCP tools."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, suppress
from contextvars import ContextVar, copy_context
from dataclasses import replace
from email.utils import parsedate_to_datetime
import math
from pathlib import Path
import random
from secrets import token_hex
import sqlite3
from threading import Event, Thread
import time
from typing import Callable, TypeVar

import requests

from . import receipts
from .admission import Charge, GatewayError, Limits, acquire, check, config, finish, pause
from .receipts import recover_local_writes, resolve_write
from .runtime_store import Scope, Target, append, database, digest, safe_label
from .telemetry import dashboard, flush_traces, record_outcome, stats

__all__ = [
    "GatewayError", "Charge", "ContextExecutor", "call", "check_http", "current_scope",
    "execution_scope", "degrade", "record_outcome", "stats", "dashboard", "flush_traces",
    "request_timeout", "recover_local_writes", "resolve_write", "write_slot", "write_identity",
    "approved_backup",
]

_T = TypeVar("_T")
_SCOPE: ContextVar[Scope | None] = ContextVar("orchestra_scope", default=None)
_CUTOFF = ContextVar("request_end", default=None)
_SLOT = ContextVar("image_slot", default=None)
_RETRYABLE = {"timeout", "throttled", "unavailable", "invalid_output"}
_OBSERVE = ContextVar("operation_events", default=None)


@contextmanager
def observe_calls(callback):
    token = _OBSERVE.set(callback)
    try:
        yield
    finally:
        _OBSERVE.reset(token)


def _notify(scope, target, attempt, status):
    callback = _OBSERVE.get()
    if callback:
        with suppress(Exception):
            callback(scope.label, target.kind, target.operation, attempt, status)


class ContextExecutor(ThreadPoolExecutor):
    """Copy a node's context for each submission, including parallel search and plotting."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(copy_context().run, fn, *args, **kwargs)


def current_scope() -> Scope | None:
    return _SCOPE.get()


@contextmanager
def execution_scope(root, task_id, user_id, project_id, node, *, version="",
                    deadline=None, max_cost=None, cancelled=None):
    scope = Scope(Path(root), task_id, user_id, project_id, node, version,
                  deadline, max_cost, cancelled)
    token = _SCOPE.set(scope)
    started, clock = time.time(), time.monotonic()
    status = "ok"
    try:
        check(scope)
        yield scope
    except BaseException as exc:
        status = exc.code if isinstance(exc, GatewayError) else "failed"
        raise
    finally:
        _SCOPE.reset(token)
        with database(scope.root) as db:
            append(db, scope, "node", status, span=scope.span, started=started,
                   elapsed=time.monotonic() - clock)


@contextmanager
def write_slot(figure, round_index=0):
    """The same generated figure may have a different prompt after process restart."""
    token = _SLOT.set(digest(figure, round_index))
    try:
        yield
    finally:
        _SLOT.reset(token)


def write_identity(payload):
    return _SLOT.get() or digest(payload)


def degrade(reason: str, dependency: str, action: str):
    """Record a classified cause, affected dependency and recovery action."""
    scope = current_scope()
    if scope:
        target = Target(provider=safe_label(dependency), operation=safe_label(action))
        with database(scope.root) as db:
            append(db, scope, "degrade", reason, target)


def approved_backup(model: str) -> str | None:
    """No global wildcard. A backup is whitelisted for an exact user, project and model."""
    scope = current_scope()
    if scope:
        try:
            candidate = (config("ORCHESTRA_FALLBACK_MODELS_JSON")
                         .get(scope.user_id, {}).get(scope.project_id, {}).get(model))
        except AttributeError:
            raise GatewayError("invalid_request") from None
        if isinstance(candidate, str) and candidate.strip() and candidate.strip() != model:
            return candidate.strip()
    return None


def request_timeout(default: float = 60.) -> float:
    scope = current_scope()
    if scope:
        check(scope)
    cutoffs = (_CUTOFF.get(), scope.deadline if scope else None)
    return min([default] + [max(.001, end - time.monotonic()) for end in cutoffs if end is not None])


def _delay(header):
    if header is None:
        return None
    try:
        seconds = float(header)
    except (ValueError, TypeError):
        try:
            seconds = parsedate_to_datetime(header).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0., seconds) if math.isfinite(seconds) else None


def _status_error(status, headers):
    if status in (401, 403):
        return GatewayError("authentication", http_status=status)
    if status == 429:
        return GatewayError("throttled", _delay(headers.get("Retry-After")), http_status=status)
    if status == 408:
        return GatewayError("timeout", http_status=status)
    if status in (500, 502, 503, 504, 507, 508, 520, 521, 522, 523, 524):
        return GatewayError("unavailable", _delay(headers.get("Retry-After")), http_status=status)
    return GatewayError("invalid_request" if 400 <= status < 500 else "invalid_response",
                        http_status=status)


def check_http(response):
    if not 200 <= response.status_code < 300:
        raise _status_error(response.status_code, getattr(response, "headers", None) or {})
    return response


def _classify(exc):
    if isinstance(exc, GatewayError):
        return exc
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if isinstance(status, int):
        return _status_error(status, getattr(response, "headers", None) or {})
    if isinstance(exc, (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema,
                        requests.exceptions.InvalidHeader, requests.exceptions.InvalidSchema)):
        return GatewayError("invalid_request")
    if isinstance(exc, (TimeoutError, requests.Timeout)) or type(exc).__name__ == "APITimeoutError":
        return GatewayError("timeout")
    if isinstance(exc, (OSError, requests.ConnectionError, sqlite3.OperationalError)) or (
            type(exc).__name__ == "APIConnectionError"):
        return GatewayError("unavailable")
    return GatewayError("invalid_response")


def _start(fn, scope, end, stopped, future):
    def run():
        try:
            _CUTOFF.set(end)
            if scope:
                parent = scope.cancelled

                def cancelled():
                    return stopped.is_set() or (parent is not None and parent())

                nested = replace(scope, cancelled=cancelled, deadline=end)
                _SCOPE.set(nested)
                check(nested)
            if stopped.is_set():
                raise GatewayError("cancelled")
            future.set_result(fn())
        except BaseException as exc:
            future.set_exception(exc)

    context = copy_context()
    Thread(target=context.run, args=(run,), name="orchestra-request", daemon=True).start()


def _execute(fn, scope, timeout, on_cancel, future):
    """Bound wall time as well as network inactivity. Quarantine non-cooperative work."""
    stopped = Event()
    try:
        end = time.monotonic() + request_timeout(timeout)
        _start(fn, scope, end, stopped, future)
    except BaseException:
        future.cancel()
        raise
    try:
        while not future.done():
            if scope:
                check(scope)
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise GatewayError("timeout")
            with suppress(TimeoutError):
                future.result(timeout=min(remaining, .05))
        return future.result()
    finally:
        if not future.done():
            stopped.set()
            if on_cancel:
                with suppress(Exception):
                    on_cancel()


def _release(scope, ticket):
    # A synchronous HTTP operation cannot always be interrupted. Keep counting
    # its slot until its thread exits, even if the caller has already moved on.
    if not scope.root.is_dir():
        return
    with suppress(OSError, sqlite3.Error):
        with database(scope.root) as db:
            db.execute("UPDATE events SET running=0 WHERE id=?", (ticket,))


def _charged(measure, outcome, reservation):
    if measure is not None:
        with suppress(Exception):
            actual = measure(outcome)
            if isinstance(actual, Charge):
                return actual
    return reservation


def _prior(scope, target, receipt, lookup):
    def query():
        return call(target.kind, target.provider, target.operation + "_status", lookup,
                    model=target.model, attempts=1, timeout=5.)

    try:
        found, result = receipts.recover(scope, receipt, query if lookup is not None else None)
    except GatewayError:
        degrade("uncertain_write", target.provider, "verify")
        raise
    if found:
        with database(scope.root) as db:
            append(db, scope, "receipt", "reused", target)
    return found, result


def call(kind: str, provider: str, operation: str, fn: Callable[[], _T], *,
         model: str = "", estimated_cost: float | None = 0., tokens: int = 0,
         attempts: int | None = None, timeout: float | None = None, on_cancel=None,
         minimum_interval: float = 0., single_connection: bool = False,
         write_key=None, lookup=None, measure: Callable[[object], Charge | None] | None = None) -> _T:
    """Run one logical operation. Only this layer performs transient retries.

    A measure callback may return a precise charge for either a result or an
    exception. Without a reported charge, retain the conservative reservation.
    Use estimated_cost=None for an unpriced service. Write results must be JSON.
    """
    scope = current_scope()
    if not scope:
        return fn() if timeout is None else _execute(fn, None, timeout, on_cancel, Future())
    check(scope)
    target = Target(kind, safe_label(provider), safe_label(operation), safe_label(model))
    limits = Limits.for_target(target)
    if minimum_interval or single_connection:
        limits = replace(limits, interval=max(limits.interval, minimum_interval),
                         concurrency=1 if single_connection else limits.concurrency)
    if attempts is not None:
        if type(attempts) is not int or not 1 <= attempts <= 3:
            raise GatewayError("invalid_request")
        limits = replace(limits, attempts=min(limits.attempts, attempts))
    if timeout is not None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise GatewayError("invalid_request")
        limits = replace(limits, timeout=min(limits.timeout, timeout))
    source = ("unknown" if estimated_cost is None else
              "estimate" if estimated_cost or tokens else "measured")
    reserve = Charge(tokens, estimated_cost or 0., source)
    receipt = receipts.key(scope, target, write_key) if write_key is not None else None
    if receipt:
        found, value = _prior(scope, target, receipt, lookup)
        if found:
            return value

    call_id = token_hex(8)
    for attempt in range(1, limits.attempts + 1):
        try:
            ticket = acquire(scope, target, limits, attempt, reserve, receipt, call_id)
        except GatewayError as exc:
            with database(scope.root) as db:
                event = "throttle" if exc.code == "throttled" else "denied"
                append(db, scope, event, exc.code, target, retry_after=exc.retry_after)
            if exc.code == "uncertain_write" and receipt:
                found, value = _prior(scope, target, receipt, lookup)
                if found:
                    return value
            raise

        dispatched = Event()

        def run(ticket=ticket, dispatched=dispatched):
            # A nested network request or DB access belongs to this MCP attempt.
            _SCOPE.set(replace(current_scope(), span=ticket))
            dispatched.set()
            result = fn()
            if isinstance(getattr(result, "status_code", None), int):
                check_http(result)
            if receipt:
                receipts.commit(scope, receipt, ticket, result)
            return result

        _notify(scope, target, attempt, "started")
        started = time.monotonic()
        future = Future()
        error = None
        try:
            outcome = _execute(run, scope, limits.timeout, on_cancel, future)
        except BaseException as exc:
            # Release slots and preserve any uncertain writes on interruption.
            outcome = exc
            error = _classify(exc) if isinstance(exc, Exception) else GatewayError("cancelled")
        elapsed = time.monotonic() - started
        actual = _charged(measure, outcome, reserve) if dispatched.is_set() else Charge()
        status = error.code if error else "ok"
        delay = error.retry_after if error else None
        if status in _RETRYABLE and delay is None:
            delay = limits.backoff * 2 ** (attempt - 1) * random.uniform(.8, 1.2)
        lingering = not future.done()
        finish(scope, target, limits, ticket, status, elapsed, actual, delay, running=lingering,
               http_status=error.http_status if error else None)
        _notify(scope, target, attempt, status)
        if lingering:
            future.add_done_callback(lambda _, ticket=ticket: _release(scope, ticket))
        if not error:
            check(scope)
            return outcome
        if not isinstance(outcome, Exception):
            if receipt:
                receipts.failed(scope, receipt, ticket, definite=not dispatched.is_set() and not lingering)
            raise outcome
        if receipt:
            definite = ((not dispatched.is_set() and not lingering)
                        or status in {"authentication", "forbidden", "throttled"}
                        or status == "invalid_request" and error.http_status != 409)
            receipts.failed(scope, receipt, ticket, definite=definite)
            if not definite:
                found, value = _prior(scope, target, receipt, lookup)
                if found:
                    check(scope)
                    return value
                raise GatewayError("uncertain_write")
        if status not in _RETRYABLE or attempt == limits.attempts:
            raise error from None
        pause(scope, delay)
    raise AssertionError("unreachable")
