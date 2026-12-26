"""Retryable failures, Retry-After parsing and provider error translation."""

import math
import sqlite3
import time
from email.utils import parsedate_to_datetime

import requests

from research_core.common.exceptions import GatewayError

RETRYABLE = {"timeout", "throttled", "unavailable", "invalid_output"}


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
    return max(0.0, seconds) if math.isfinite(seconds) else None


def _status_error(status, headers):
    if status in (401, 403):
        return GatewayError("authentication", http_status=status)
    if status == 429:
        return GatewayError("throttled", _delay(headers.get("Retry-After")), http_status=status)
    if status == 408:
        return GatewayError("timeout", http_status=status)
    if status in (500, 502, 503, 504, 507, 508, 520, 521, 522, 523, 524):
        return GatewayError("unavailable", _delay(headers.get("Retry-After")), http_status=status)
    return GatewayError(
        "invalid_request" if 400 <= status < 500 else "invalid_response", http_status=status
    )


def check_http(response):
    if not 200 <= response.status_code < 300:
        raise _status_error(response.status_code, getattr(response, "headers", None) or {})
    return response


def classify(exc):
    if isinstance(exc, GatewayError):
        return exc
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if isinstance(status, int):
        return _status_error(status, getattr(response, "headers", None) or {})
    if isinstance(
        exc,
        (
            requests.exceptions.InvalidURL,
            requests.exceptions.MissingSchema,
            requests.exceptions.InvalidHeader,
            requests.exceptions.InvalidSchema,
        ),
    ):
        return GatewayError("invalid_request")
    if isinstance(exc, (TimeoutError, requests.Timeout)) or type(exc).__name__ == "APITimeoutError":
        return GatewayError("timeout")
    if isinstance(exc, (OSError, requests.ConnectionError, sqlite3.OperationalError)) or (
        type(exc).__name__ == "APIConnectionError"
    ):
        return GatewayError("unavailable")
    return GatewayError("invalid_response")
