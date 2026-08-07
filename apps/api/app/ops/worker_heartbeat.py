"""Redis worker heartbeat (``purp-worker-heartbeat/v1``).

The live-trading readiness gate must be able to prove the *worker* process is
alive and cycling, not merely that the API answers HTTP. A wedged agent loop
(deadlocked, thread-starved, or crash-looping before it can log) still leaves
the API serving requests, so API liveness alone is not evidence the trading
brain is running. This module has the worker write a short-TTL heartbeat to
Redis at the top of every cycle; ``/health/worker`` reads it and fails closed
when it is missing or stale.

Fail-closed is the binding property here. Every read path that cannot produce a
*fresh, well-formed* heartbeat resolves to "not ok" rather than assuming health:
a missing key, a Redis outage, corrupt JSON, an unexpected schema, or an aged
timestamp all deny readiness. The write path never crashes the worker loop
(returning ``False`` instead) unless Redis is explicitly *required*, mirroring
``app/v1/rate_limit.py``'s graceful-degradation contract.

This module never logs, returns, or embeds the Redis URL or any error text: the
readiness surface is unauthenticated, so a leaked DSN would be a credential
disclosure.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

__all__ = [
    "HEARTBEAT_KEY",
    "HEARTBEAT_TTL_SECONDS",
    "HEARTBEAT_SCHEMA",
    "MAX_AGE_SECONDS",
    "max_age_seconds",
    "write_heartbeat",
    "read_heartbeat",
]

HEARTBEAT_KEY = "purp:worker:heartbeat"
HEARTBEAT_SCHEMA = "purp-worker-heartbeat/v1"
# TTL well above the ~60s cycle so a single slow cycle does not expire the key,
# but short enough that a dead worker's heartbeat disappears within minutes.
HEARTBEAT_TTL_SECONDS = 900
# Default freshness bound for the readiness gate. Overridable so ops can tighten
# or (briefly) relax the staleness threshold without a code change.
MAX_AGE_SECONDS = 180

# Wall-clock time this process first imported the module. Used as ``started_at``
# so a consumer can distinguish "just restarted" from "running for hours".
_PROCESS_STARTED_AT = time.time()


def max_age_seconds() -> float:
    """The freshness bound, honoring ``PURP_WORKER_HEARTBEAT_MAX_AGE_SECONDS``.

    Read from the environment on every call (not cached at import) so tests and
    ops can override it without reloading the module. A malformed override falls
    back to the conservative default rather than opening the gate wider.
    """
    raw = os.environ.get("PURP_WORKER_HEARTBEAT_MAX_AGE_SECONDS")
    if raw is None:
        return float(MAX_AGE_SECONDS)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(MAX_AGE_SECONDS)
    return value if value > 0 else float(MAX_AGE_SECONDS)


def _submission_enabled() -> bool:
    """Parse ``PURP_LIVE_SUBMISSION_ENABLED`` (default False, fail closed)."""
    raw = os.environ.get("PURP_LIVE_SUBMISSION_ENABLED", "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _redis_client() -> Any:
    """Construct a short-timeout Redis client from runtime settings.

    ``settings`` is imported *inside* the function so tests can monkeypatch
    ``settings.runtime_redis_url`` (and so this factory is a single, small seam
    tests replace to inject an in-memory fake). Timeouts are short: a hung Redis
    must surface as "no heartbeat" quickly, never block the worker cycle or an
    unauthenticated health probe.
    """
    from app.config import settings
    from redis import Redis

    return Redis.from_url(
        settings.runtime_redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def write_heartbeat(
    *,
    loops: dict[str, bool],
    last_success_ts: float | None = None,
    last_error_ts: float | None = None,
    degraded_reason: str | None = None,
) -> bool:
    """Write the current heartbeat with a bounded TTL. Returns success.

    Never raises on a Redis failure *unless* distributed Redis is required
    (``settings.runtime_require_redis``): a transient Redis blip must not kill
    the worker loop, but an operator who mandated Redis wants the failure to be
    loud. On the graceful path it returns ``False`` so the caller can carry on.

    ``degraded_reason`` must already be a sanitized code (e.g. an exception
    *class* name), never a raw message — this payload is surfaced verbatim on an
    unauthenticated endpoint.
    """
    from app.config import settings
    from app.ops.build_health import load_build_info

    build = load_build_info()
    source_git_sha = build.get("source_git_sha") if build else None

    payload = {
        "schema": HEARTBEAT_SCHEMA,
        "ts": time.time(),
        "started_at": _PROCESS_STARTED_AT,
        "source_git_sha": source_git_sha,
        "loops": loops,
        "last_success_ts": last_success_ts,
        "last_error_ts": last_error_ts,
        "degraded_reason": degraded_reason,
        "submission_enabled": _submission_enabled(),
    }
    try:
        client = _redis_client()
        client.set(HEARTBEAT_KEY, json.dumps(payload), ex=HEARTBEAT_TTL_SECONDS)
        return True
    except Exception:  # noqa: BLE001 - redis drivers raise varied error types
        if settings.runtime_require_redis:
            raise
        return False


def read_heartbeat() -> dict[str, Any] | None:
    """Read and parse the heartbeat, or ``None`` when there is nothing usable.

    Returns ``None`` for a missing key, a Redis error, non-JSON content, or a
    JSON value that is not an object. A *present but schema-mismatched* object is
    returned as-is: the caller (``/health/worker``) must be able to tell an
    ``invalid_heartbeat`` (wrong schema — a deploy/version skew) apart from a
    ``missing_heartbeat`` (nothing there), which it cannot do if this collapsed
    both to ``None``. Schema validation therefore lives in the route.
    """
    try:
        client = _redis_client()
        raw = client.get(HEARTBEAT_KEY)
    except Exception:  # noqa: BLE001 - fail closed on any redis error
        return None
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data
