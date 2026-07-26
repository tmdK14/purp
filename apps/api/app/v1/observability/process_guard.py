"""Deterministic multi-worker startup guard (Phase 6 WS3 Task 1).

Prometheus counters exposed by this API process are process-local. If the
API ever runs behind a multi-worker server (gunicorn `--workers`, uvicorn
`--workers`/`UVICORN_WORKERS`, a PaaS `WEB_CONCURRENCY` > 1, or a future
multiprocess-metrics opt-in), each worker would report a fraction of the
true counts with no aggregation in front of them -- every counter becomes
silently wrong rather than obviously broken. Until multiprocess metrics
support (`PURP_METRICS_MULTIPROC`) is actually implemented, the only safe
answer is to refuse to start.

Detection is deliberately NOT based on hostname, provider, or platform
guesses -- those are unreliable and drift as infrastructure changes. It is
based on a small set of concrete, well-known environment-variable
indicators that name a worker count directly.

This guard runs in EVERY environment (development, staging, production).
It is not environment-gated: a misconfigured multi-worker launch in
development is just as unsafe for this process's metrics as one in
production, and catching it early is cheaper than debugging silently wrong
dashboards later.

Note: the separate worker process started via `apps/api/start_worker.py`
is a distinct OS process outside this guard's scope entirely -- it is not
part of the FastAPI process this guard protects, and its activity is not
represented in the API's Prometheus counters at all (see
`app/v1/observability/__init__.py`).
"""
from __future__ import annotations

import os
import re
from typing import Mapping


def _positive_int(raw: str | None) -> int | None:
    """Parse a positive integer from an env value; None if not parseable."""
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value


def _gunicorn_workers(raw: str | None) -> int | None:
    """Extract a worker count from GUNICORN_CMD_ARGS, e.g. "--workers=3" or "-w 4"."""
    if not raw:
        return None
    match = re.search(r"(?:--workers[= ]|-w\s+)(\d+)", raw)
    if not match:
        return None
    return int(match.group(1))


def assert_single_process(env: Mapping[str, str] | None = None) -> None:
    """Raise RuntimeError if a deterministic multi-worker indicator is present.

    Reads from `os.environ` by default; accepts an injected mapping for
    testability. Returns None (no raise) when no indicator names more than
    one worker.
    """
    source: Mapping[str, str] = env if env is not None else os.environ

    web_concurrency = _positive_int(source.get("WEB_CONCURRENCY"))
    if web_concurrency is not None and web_concurrency > 1:
        raise RuntimeError(
            f"Multi-worker deployment detected (WEB_CONCURRENCY={web_concurrency}); "
            "Prometheus counters in this process are not safe to serve across "
            "multiple workers. Run with a single worker, or implement and enable "
            "PURP_METRICS_MULTIPROC before removing this guard."
        )

    uvicorn_workers = _positive_int(source.get("UVICORN_WORKERS"))
    if uvicorn_workers is not None and uvicorn_workers > 1:
        raise RuntimeError(
            f"Multi-worker deployment detected (UVICORN_WORKERS={uvicorn_workers}); "
            "Prometheus counters in this process are not safe to serve across "
            "multiple workers. Run with a single worker, or implement and enable "
            "PURP_METRICS_MULTIPROC before removing this guard."
        )

    gunicorn_workers = _gunicorn_workers(source.get("GUNICORN_CMD_ARGS"))
    if gunicorn_workers is not None and gunicorn_workers > 1:
        raise RuntimeError(
            f"Multi-worker deployment detected (GUNICORN_CMD_ARGS workers="
            f"{gunicorn_workers}); Prometheus counters in this process are not "
            "safe to serve across multiple workers. Run with a single worker, "
            "or implement and enable PURP_METRICS_MULTIPROC before removing "
            "this guard."
        )

    metrics_multiproc = (source.get("PURP_METRICS_MULTIPROC") or "").strip().lower()
    if metrics_multiproc in {"1", "true", "yes", "on"}:
        raise RuntimeError(
            "PURP_METRICS_MULTIPROC is set, but multiprocess-safe metrics are "
            "not yet implemented; refusing to start with this opt-in enabled."
        )
