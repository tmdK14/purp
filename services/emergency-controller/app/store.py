"""Durable, restart-safe incident store (Plan 3).

The emergency controller's whole reason to exist is to survive a crash mid-exit:
an in-flight fail-closed flatten MUST resume with the same ``attempt_number`` and
the same audit trail after a process restart. :class:`InMemoryIncidentStore`
(see :mod:`app.ports`) deliberately cannot do that, so production wires this
SQLAlchemy-Core-backed store instead.

Design constraints enforced here:

* **SQLAlchemy Core only.** This private deployable must NOT import ``apps/api``
  ORM models or any application schema -- it owns two small, self-contained
  tables defined with :class:`~sqlalchemy.MetaData` / :class:`~sqlalchemy.Table`.
  No Alembic; :func:`ensure_schema` is idempotent (``create_all(checkfirst=True)``).
* **Every write commits before returning.** Restart-safety depends on durability;
  a buffered, uncommitted emergency exit that is lost on crash defeats the point.
  All writes run inside :meth:`Engine.begin`, which commits on context exit.
* **Fail closed and sanitized.** Any database error is re-raised as
  :class:`ControllerPortUnavailable` with a STATIC message -- never the DSN,
  credentials, host, or the underlying driver error (which can embed the DSN).
  The exception is raised ``from None`` so no chained traceback leaks the DSN.
* **Store nothing sensitive.** Only the fields on :class:`ExitState` /
  :class:`ExitAttempt` are persisted: status, attempt number, a sanitized reason,
  an opaque venue submission reference, and timestamps. Never payloads, keys,
  signatures, addresses, or prices.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.ports import ControllerPortUnavailable, ExitAttempt, ExitState

__all__ = [
    "SqlIncidentStore",
    "create_engine_from_dsn",
    "ensure_schema",
]

_DEFAULT_PREFIX = "emergency_"

# Static, sanitized failure messages. They intentionally carry NO DSN, host,
# credential, or driver detail -- the controller only needs to know the store is
# unavailable so it can treat the cycle as a retryable, fail-closed failure.
_ERR_ENGINE = "incident store engine could not be created from the configured DSN"
_ERR_SCHEMA = "incident store schema could not be ensured"
_ERR_READ = "incident store read failed"
_ERR_WRITE = "incident store write failed"
_ERR_AUDIT = "incident store audit write failed"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _define_tables(metadata: MetaData, table_prefix: str) -> tuple[Table, Table]:
    """Define the two incident tables on ``metadata`` and return them.

    * ``{prefix}exit_state`` -- one row per agent holding the CURRENT
      :class:`ExitState` (upserted). This is what a restarted controller reads to
      resume ``attempt_number``.
    * ``{prefix}exit_attempts`` -- an append-only audit trail: one row per action
      the controller took (submits and tolerated cancel failures).
    """
    state = Table(
        f"{table_prefix}exit_state",
        metadata,
        Column("agent_id", String(255), primary_key=True),
        Column("status", String(64), nullable=False),
        Column("attempt_number", Integer, nullable=False),
        Column("last_reason", Text, nullable=False),
        Column("updated_at", DateTime(timezone=True), nullable=False),
    )
    attempts = Table(
        f"{table_prefix}exit_attempts",
        metadata,
        Column("id", Integer, primary_key=True, autoincrement=True),
        Column("agent_id", String(255), nullable=False, index=True),
        Column("kind", String(64), nullable=False),
        Column("attempt_number", Integer, nullable=False),
        Column("reason", Text, nullable=False),
        Column("submission_ref", String(255), nullable=True),
        Column("created_at", DateTime(timezone=True), nullable=False),
    )
    return state, attempts


def create_engine_from_dsn(dsn: str) -> Engine:
    """Create a SQLAlchemy :class:`Engine` from ``dsn``, failing closed.

    A malformed DSN or unknown dialect raises :class:`ControllerPortUnavailable`
    with a sanitized message -- the DSN (which may embed credentials/host) is
    never included, and the original error is suppressed (``from None``).
    """
    try:
        return create_engine(dsn)
    except Exception:  # noqa: BLE001 -- deliberately broad: never leak the DSN.
        raise ControllerPortUnavailable(_ERR_ENGINE) from None


def ensure_schema(engine: Engine, *, table_prefix: str = _DEFAULT_PREFIX) -> None:
    """Create the incident tables if absent. Idempotent; safe to call on boot."""
    metadata = MetaData()
    _define_tables(metadata, table_prefix)
    try:
        metadata.create_all(engine, checkfirst=True)
    except SQLAlchemyError:
        raise ControllerPortUnavailable(_ERR_SCHEMA) from None


class SqlIncidentStore:
    """Durable :class:`~app.ports.IncidentStorePort` backed by SQLAlchemy Core.

    ``load_state``/``save_state`` operate on the current-state table (upsert);
    ``record_attempt`` appends to the audit table. Every write commits before
    returning, and every database error surfaces as a sanitized
    :class:`ControllerPortUnavailable`.
    """

    def __init__(self, *, engine: Engine, table_prefix: str = _DEFAULT_PREFIX) -> None:
        self._engine = engine
        self._metadata = MetaData()
        self._state, self._attempts = _define_tables(self._metadata, table_prefix)

    # -------------------------------------------------------------- read
    def load_state(self, agent_id: str) -> ExitState | None:
        """Return the persisted :class:`ExitState` for ``agent_id`` or ``None``."""
        t = self._state
        try:
            with self._engine.connect() as conn:
                row = conn.execute(
                    select(
                        t.c.status, t.c.attempt_number, t.c.last_reason
                    ).where(t.c.agent_id == agent_id)
                ).first()
        except SQLAlchemyError:
            raise ControllerPortUnavailable(_ERR_READ) from None
        if row is None:
            return None
        return ExitState(
            status=row.status,
            attempt_number=row.attempt_number,
            last_reason=row.last_reason,
        )

    # -------------------------------------------------------------- write
    def save_state(self, agent_id: str, state: ExitState) -> None:
        """Upsert the current :class:`ExitState` for ``agent_id`` and COMMIT.

        Portable upsert (no dialect-specific ``ON CONFLICT``): attempt an UPDATE
        inside a transaction and INSERT when no row was affected. The
        ``engine.begin()`` block commits on exit, so the state is durable before
        this method returns.
        """
        t = self._state
        now = _now()
        try:
            with self._engine.begin() as conn:
                result = conn.execute(
                    update(t)
                    .where(t.c.agent_id == agent_id)
                    .values(
                        status=state.status,
                        attempt_number=state.attempt_number,
                        last_reason=state.last_reason,
                        updated_at=now,
                    )
                )
                if result.rowcount == 0:
                    conn.execute(
                        insert(t).values(
                            agent_id=agent_id,
                            status=state.status,
                            attempt_number=state.attempt_number,
                            last_reason=state.last_reason,
                            updated_at=now,
                        )
                    )
        except SQLAlchemyError:
            raise ControllerPortUnavailable(_ERR_WRITE) from None

    def record_attempt(self, agent_id: str, attempt: ExitAttempt) -> None:
        """Append one audit record for ``agent_id`` and COMMIT."""
        t = self._attempts
        try:
            with self._engine.begin() as conn:
                conn.execute(
                    insert(t).values(
                        agent_id=agent_id,
                        kind=attempt.kind,
                        attempt_number=attempt.attempt_number,
                        reason=attempt.reason,
                        submission_ref=attempt.submission_ref,
                        created_at=_now(),
                    )
                )
        except SQLAlchemyError:
            raise ControllerPortUnavailable(_ERR_AUDIT) from None
