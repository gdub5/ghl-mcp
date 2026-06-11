"""Thin GHL REST client with retry-on-transient-failure and loud, sanitized errors."""

import os
import random
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

# Your GHL location (sub-account) ID — found in GHL under Settings > Business Profile.
LOC   = os.environ.get("GHL_LOCATION_ID", "")
BASE  = "https://services.leadconnectorhq.com"

_MAX_RETRIES        = 3
_TIMEOUT            = 15
_RETRY_DEFAULT      = 1.0
_RETRY_AFTER_MAX    = 30.0   # never sleep longer than this
_BACKOFF_BASE       = 0.5    # exponential backoff base (seconds)
_ERROR_BODY_MAX     = 300    # truncate upstream error body in exception messages
_IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS", "PUT", "DELETE"}
# Transient HTTP statuses worth retrying for idempotent methods.
_RETRY_STATUSES     = {408, 425, 429, 500, 502, 503, 504}

# Patterns redacted from any error body before it surfaces to MCP callers.
_REDACTIONS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I), "Bearer [REDACTED]"),
    (re.compile(r"pit-[A-Za-z0-9\-]+"),               "pit-[REDACTED]"),
    (re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+"),       "[REDACTED_EMAIL]"),
]


class GHLAPIError(RuntimeError):
    """Raised on any non-2xx GHL response, transport failure, or malformed body."""

    def __init__(self, method: str, path: str, status: int | None, attempts: int, detail: str):
        self.method   = method
        self.path     = path
        self.status   = status
        self.attempts = attempts
        super().__init__(
            f"GHL API error {status} on {method} {path} (attempts={attempts}): {detail}"
        )


def _get_token() -> str:
    """Read GHL_TOKEN at call time so missing-env doesn't crash module import."""
    token = os.environ.get("GHL_TOKEN")
    if not token:
        raise GHLAPIError(
            method="-", path="-", status=None, attempts=0,
            detail="GHL_TOKEN environment variable is not set.",
        )
    return token


def _headers() -> dict:
    return {
        "Authorization": f"Bearer {_get_token()}",
        "Version": "2021-07-28",
        "Content-Type": "application/json",
    }


def _redact(text: str) -> str:
    """Strip bearer tokens, pit- prefixed tokens, and email addresses from error bodies."""
    out = text
    for pat, repl in _REDACTIONS:
        out = pat.sub(repl, out)
    return out


def redact(text: str) -> str:
    """Public alias for error-body redaction, reused by the tool layer (ghl_mcp)."""
    return _redact(text)


def _backoff_delay(attempt: int) -> float:
    """Full-jitter exponential backoff in seconds, capped at _RETRY_AFTER_MAX.

    attempt is 1-based; the delay grows as base * 2**(attempt-1) and is then
    jittered uniformly in [0, ceiling] to avoid synchronized retry storms.
    """
    ceiling = min(_RETRY_AFTER_MAX, _BACKOFF_BASE * (2 ** (attempt - 1)))
    return random.uniform(0.0, ceiling)


def _parse_retry_after(value: str) -> float:
    """Return retry delay in seconds from a Retry-After header value, clamped to [0, _RETRY_AFTER_MAX]."""
    try:
        delay = float(value)
        return min(max(delay, 0.0), _RETRY_AFTER_MAX)
    except (TypeError, ValueError):
        pass
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delay = (dt - datetime.now(timezone.utc)).total_seconds()
        return min(max(delay, 0.0), _RETRY_AFTER_MAX)
    except Exception:
        return _RETRY_DEFAULT


def api(method: str, path: str, data: dict | None = None, params: dict | None = None) -> dict:
    """Make an authenticated GHL API call.

    For idempotent methods (GET/HEAD/OPTIONS/PUT/DELETE), retries on transport
    failures (timeouts, connection errors) and transient HTTP statuses
    (408/425/429/500/502/503/504) up to _MAX_RETRIES with capped, jittered
    backoff. 429 honors Retry-After. POST is never auto-retried, to avoid
    creating duplicates when a write may have already been applied server-side.

    Raises GHLAPIError on exhausted retries, any other non-2xx response,
    transport failure, or malformed body. Error messages are sanitized for
    tokens and emails.
    """
    method_upper = method.upper()
    url = f"{BASE}{path}"
    idempotent = method_upper in _IDEMPOTENT_METHODS
    attempt = 0

    if not LOC:
        # Checked here rather than at import so a missing env var surfaces as a
        # clear tool error instead of a server-startup crash. By the time api()
        # runs, an empty LOC may already be baked into the path or params, so no
        # request is allowed out without it.
        raise GHLAPIError(
            method=method_upper, path=path, status=None, attempts=0,
            detail="GHL_LOCATION_ID environment variable is not set "
                   "(your GHL location / sub-account ID).",
        )

    headers = _headers()  # raises GHLAPIError if token missing

    while True:
        attempt += 1
        try:
            resp = requests.request(
                method_upper,
                url,
                headers=headers,
                json=data,
                params=params,
                timeout=_TIMEOUT,
            )
        except requests.RequestException as exc:
            # Transport failure: retry idempotent methods, never retry writes.
            if idempotent and attempt < _MAX_RETRIES:
                time.sleep(_backoff_delay(attempt))
                continue
            raise GHLAPIError(
                method=method_upper, path=path, status=None, attempts=attempt,
                detail=f"transport failure: {type(exc).__name__}: {_redact(str(exc))[:_ERROR_BODY_MAX]}",
            )

        status = resp.status_code
        body   = resp.text or ""

        if status in _RETRY_STATUSES:
            if idempotent and attempt < _MAX_RETRIES:
                if status == 429:
                    delay = _parse_retry_after(resp.headers.get("Retry-After", ""))
                else:
                    retry_after = resp.headers.get("Retry-After")
                    delay = _parse_retry_after(retry_after) if retry_after else _backoff_delay(attempt)
                time.sleep(delay)
                continue
            kind = "rate limited" if status == 429 else f"server error {status}"
            detail = (
                f"{kind}; not auto-retrying non-idempotent request"
                if not idempotent
                else f"{kind} after max retries"
            )
            raise GHLAPIError(
                method=method_upper, path=path, status=status, attempts=attempt, detail=detail,
            )

        if not (200 <= status < 300):
            raise GHLAPIError(
                method=method_upper, path=path, status=status, attempts=attempt,
                detail=_redact(body)[:_ERROR_BODY_MAX],
            )

        if status == 204 or not (resp.content or b""):
            return {}

        try:
            return resp.json()
        except ValueError as exc:
            raise GHLAPIError(
                method=method_upper, path=path, status=status, attempts=attempt,
                detail=f"invalid JSON body ({type(exc).__name__}): {_redact(body)[:_ERROR_BODY_MAX]}",
            )
