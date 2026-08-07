"""Read-only live-execution safety counts (``/health/execution``).

The readiness gate must be able to see, at a glance and without authentication,
whether the live-execution subsystem is in a state that should *block* trading:
an active halt, an order the system has lost track of, a half-finished key
registration, or a submitted order that was never reconciled. Each is expressed
as a single non-negative count so the surface leaks no order details, wallet
addresses, or error text — only "how many".

Every query is a plain ``COUNT`` with no writes. Boolean/text comparisons are
bound as parameters (not string-formatted) so the same SQL is correct on both
the SQLite test engine and the PostgreSQL staging database, and so no value is
ever interpolated into the statement.

The caller is responsible for fail-closed error handling: this function does not
swallow database errors (a caller that returned zeroed counts on a failed query
would falsely report "all clear"). ``/health/execution`` catches any exception
and responds ``503`` instead.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text

__all__ = ["execution_health_counts"]

_ACTIVE_HALT_SQL = text(
    "SELECT COUNT(*) FROM live_halt_incidents WHERE resolved = :resolved"
)
_UNKNOWN_ORDER_SQL = text(
    "SELECT COUNT(*) FROM live_venue_orders WHERE state = :state"
)
_PENDING_REGISTRATION_SQL = text(
    "SELECT COUNT(*) FROM lighter_api_key_bindings "
    "WHERE registration_status = :registration_status OR status = :status"
)
_SUBMITTED_UNRECONCILED_SQL = text(
    "SELECT COUNT(*) FROM live_venue_orders "
    "WHERE state = :state AND resolved_at IS NULL"
)


def _scalar(session: Any, statement: Any, params: dict[str, Any]) -> int:
    """Run a COUNT and return it as a plain int (never ``None``)."""
    result = session.execute(statement, params).scalar()
    return int(result or 0)


def execution_health_counts(session: Any) -> dict[str, int]:
    """Return the four live-execution safety counts for ``session``.

    Raises on any database error (missing table, connectivity) — the caller
    fails closed on that rather than reporting a false all-clear.
    """
    return {
        "active_halt_count": _scalar(
            session, _ACTIVE_HALT_SQL, {"resolved": False}
        ),
        "unknown_venue_order_count": _scalar(
            session, _UNKNOWN_ORDER_SQL, {"state": "UNKNOWN"}
        ),
        "pending_registration_count": _scalar(
            session,
            _PENDING_REGISTRATION_SQL,
            {
                "registration_status": "PENDING",
                "status": "PENDING_REGISTRATION",
            },
        ),
        "submitted_unreconciled_count": _scalar(
            session, _SUBMITTED_UNRECONCILED_SQL, {"state": "SUBMITTED"}
        ),
    }
