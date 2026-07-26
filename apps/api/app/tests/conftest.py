"""Shared test fixtures for the app test suite.

``count_queries`` is the query-counting context manager the Phase 3 risk-context
loader tests use to prove the loader is not N+1. It listens on SQLAlchemy's
``before_cursor_execute`` event, so it counts *real* SQL emissions -- a hidden
lazy load, an autoflush, or a relationship access all show up here, which is the
whole point: the loader's "exactly three round trips" claim is only meaningful if
a fourth emission would make the count test fail.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import pytest
from sqlalchemy import event
from sqlmodel import Session


@pytest.fixture(autouse=True)
def _isolate_runtime_rate_limiter():
    """Keep the module-level ``runtime_rate_limiter`` singleton in single-process
    (in-memory) mode for every test.

    Test isolation: in CI a live Redis service is reachable at the default
    ``runtime_redis_url``. A test that enters the FastAPI lifespan (e.g.
    ``with TestClient(app):``) calls ``runtime_rate_limiter.startup()``, which
    permanently flips the *shared singleton* into Redis mode. From then on
    ``hit()`` uses Redis, each test's ``_local.clear()`` becomes a no-op, and
    every ``TestClient`` request (all from host ``testclient``) accumulates in a
    single Redis fixed-window bucket -- so later runtime tests receive ``429``
    where they expect ``200``/``426``. Locally there is no Redis, so ``startup``
    fails closed to the in-memory path and nothing leaks, which is why this only
    manifested on CI.

    There is no public ``shutdown()`` that clears the backend reference, so this
    fixture resets the private state directly (test-only): drop the Redis
    reference and clear the local buckets before and after every test. Dedicated
    Redis/rate-limiter tests construct their own limiter instances and are
    unaffected; a test that genuinely needs the singleton in Redis mode must opt
    in explicitly within its own body.
    """
    from app.main import runtime_rate_limiter

    runtime_rate_limiter._redis = None
    runtime_rate_limiter._local.clear()
    try:
        yield
    finally:
        runtime_rate_limiter._redis = None
        runtime_rate_limiter._local.clear()


class QueryCounter:
    """Accumulates the SQL statements executed while it is active."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    @property
    def total(self) -> int:
        return len(self.statements)


@contextmanager
def count_queries(session: Session) -> Iterator[QueryCounter]:
    """Count every SQL statement executed on ``session``'s engine in the block."""
    engine = session.get_bind()
    counter = QueryCounter()

    def _record(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        counter.statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", _record)


def assert_vault_invariants(session: Session, *, vault_id: int | None = None) -> None:
    """Fail the calling test if any Phase 4 accounting invariant is violated.

    Called after every scenario step so a corrupted ledger is caught at the
    transaction that corrupted it, not in a NAV number three days later.
    """
    from datetime import datetime, timezone

    from app.v1.vaults import invariants

    findings = invariants.run_invariant_checks(
        session, vault_id=vault_id, now=datetime.now(timezone.utc)
    )
    assert not findings, [f"{f.check}: {f.message} {f.details}" for f in findings]
