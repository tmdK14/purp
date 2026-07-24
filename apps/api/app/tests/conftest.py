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

from sqlalchemy import event
from sqlmodel import Session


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
