"""A fenced, priority-aware lease over a live agent's workflow lock.

This is the coordination primitive that serializes workflows per live agent.
Its contract, in one sentence: **acquire returns a lease carrying a monotonic
fencing token, and every side effect must ``validate`` its lease first, so a
worker that lost the lock -- to lease expiry or to a higher-priority preemption
-- is fenced out and cannot apply its write after the fact.**

Concurrency model
-----------------
:func:`acquire`/:func:`validate`/:func:`release`/:func:`renew` all take the
agent's single lock row ``FOR UPDATE`` on PostgreSQL, so two workers contending
for the same agent serialize on that row. SQLite has no ``FOR UPDATE`` and, in
this codebase, a single writer -- so the dialect check (mirroring
``app.jobs.agent_worker.claim_due``) degrades to a plain read there.

Why the SQLite fallback is still correct: the row lock only decides *who writes
the lock row first*. What actually protects the agent is the fencing token. On a
grant the token increments, so the previous holder's lease no longer matches the
row; its next :func:`validate` raises :class:`StaleFencingToken` and it cannot
apply a stale write. Serialization of the lock row itself is a single-writer
guarantee on SQLite and a row-lock guarantee on PostgreSQL; the *correctness* of
fencing does not depend on which.

The token increments on **every** successful acquire, including a preemption --
that is the whole point. If it only moved on expiry, a preempted-but-not-expired
holder would still validate against an unchanged token and could write over the
preemptor's work.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.trading.models.coordination import AgentWorkflowLock

from .priority import WorkflowPriority, can_preempt


@dataclass(frozen=True, slots=True)
class FencedLease:
    """A granted lease over one agent's workflow lock.

    Carries the ``fencing_token`` that was assigned at acquire time. Every
    side-effecting step passes this lease to :func:`validate`; if the row's
    token has since advanced (a newer acquire happened), this lease is stale.
    """

    live_agent_id: int
    fencing_token: int
    holder: str
    priority: int
    expires_at: datetime


class LockUnavailable(Exception):
    """Raised when the lock is held by an equal-or-higher, unexpired holder."""


class StaleFencingToken(Exception):
    """Raised when a lease is used after the lock's fencing token advanced."""


def _aware(value: datetime) -> datetime:
    """Coerce to a UTC-aware datetime.

    SQLite round-trips ``DateTime`` columns as naive, so a re-read
    ``expires_at`` must be compared on equal footing with the aware ``now`` the
    caller passes. Mirrors ``app.jobs.agent_worker._aware``.
    """
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _select_lock(session: Session, live_agent_id: int) -> AgentWorkflowLock | None:
    """Read the agent's lock row, taking it FOR UPDATE on PostgreSQL.

    On PostgreSQL the row lock serializes concurrent acquirers; on SQLite there
    is no such clause (and a single writer), so it is a plain read -- the same
    deliberate dialect check as ``claim_due``, not a blanket ``try``.
    """
    query = select(AgentWorkflowLock).where(
        AgentWorkflowLock.live_agent_id == live_agent_id
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    return session.exec(query).one_or_none()


def _is_held(row: AgentWorkflowLock, now: datetime) -> bool:
    """True iff the row is an active, unexpired lease at ``now``."""
    if not row.active or row.expires_at is None:
        return False
    return _aware(now) < _aware(row.expires_at)


def acquire(
    session: Session,
    *,
    live_agent_id: int,
    holder: str,
    priority: WorkflowPriority,
    now: datetime,
    lease_seconds: int = 30,
) -> FencedLease:
    """Acquire the agent's workflow lock, returning a fenced lease.

    Grants the lock when there is no active holder, OR the current lease has
    expired (``now >= expires_at``), OR ``priority`` strictly preempts the
    current holder's priority. On a grant the ``fencing_token`` is incremented
    (always -- even on preemption, which is what fences the previous holder),
    the holder/priority/lease window are written, and a :class:`FencedLease`
    with the *new* token is returned. Otherwise raises :class:`LockUnavailable`.
    """
    row = _select_lock(session, live_agent_id)
    if row is None:
        row = AgentWorkflowLock(live_agent_id=live_agent_id)
        session.add(row)

    if _is_held(row, now) and not can_preempt(priority, row.priority):
        raise LockUnavailable(
            f"live_agent {live_agent_id} lock held by {row.holder!r} at "
            f"priority {row.priority}; {int(priority)} cannot preempt it"
        )

    # Grant. The token ALWAYS increments on a successful acquire -- this is the
    # write that fences any previous holder, expired or preempted.
    expires_at = _aware(now) + timedelta(seconds=lease_seconds)
    row.fencing_token += 1
    row.holder = holder
    row.priority = int(priority)
    row.active = True
    row.acquired_at = _aware(now)
    row.expires_at = expires_at
    row.updated_at = _aware(now)
    session.add(row)
    session.flush()

    return FencedLease(
        live_agent_id=live_agent_id,
        fencing_token=row.fencing_token,
        holder=holder,
        priority=int(priority),
        expires_at=expires_at,
    )


def validate(session: Session, lease: FencedLease, now: datetime) -> None:
    """Assert ``lease`` is still the live holder; call before every side effect.

    Re-reads the lock row and raises :class:`StaleFencingToken` if the row's
    token no longer matches the lease, if the lock is no longer active, or if
    the lease has expired. This is the check to run before prepare, sign,
    submit, applying an ack/fill, a reconcile write, and completion.
    """
    row = _select_lock(session, lease.live_agent_id)
    if row is None:
        raise StaleFencingToken(
            f"no lock row for live_agent {lease.live_agent_id}"
        )
    if row.fencing_token != lease.fencing_token:
        raise StaleFencingToken(
            f"lease token {lease.fencing_token} superseded by "
            f"{row.fencing_token} for live_agent {lease.live_agent_id}"
        )
    if not row.active:
        raise StaleFencingToken(
            f"lock for live_agent {lease.live_agent_id} is no longer active"
        )
    if row.expires_at is None or _aware(now) >= _aware(row.expires_at):
        raise StaleFencingToken(
            f"lease for live_agent {lease.live_agent_id} has expired"
        )


def release(session: Session, lease: FencedLease, now: datetime) -> None:
    """Release the lock, but only if ``lease`` still holds it.

    Raises :class:`StaleFencingToken` if the lease's token no longer matches the
    row (a newer acquire has taken over -- there is nothing for this lease to
    release). On success clears ``active``/``holder`` but leaves
    ``fencing_token`` untouched: the token never decrements, so a later acquire
    still moves strictly forward.
    """
    row = _select_lock(session, lease.live_agent_id)
    if row is None or row.fencing_token != lease.fencing_token:
        raise StaleFencingToken(
            f"cannot release live_agent {lease.live_agent_id}: lease token "
            f"{lease.fencing_token} no longer holds the lock"
        )
    row.active = False
    row.holder = ""
    row.updated_at = _aware(now)
    session.add(row)
    session.flush()


def renew(
    session: Session,
    lease: FencedLease,
    now: datetime,
    lease_seconds: int = 30,
) -> FencedLease:
    """Extend the lease window without changing the fencing token.

    A long-running workflow renews to hold the lock past its original expiry.
    Raises :class:`StaleFencingToken` if the lease no longer matches the active
    row. Returns a fresh :class:`FencedLease` with the same token and the
    extended ``expires_at``.
    """
    row = _select_lock(session, lease.live_agent_id)
    if (
        row is None
        or row.fencing_token != lease.fencing_token
        or not row.active
    ):
        raise StaleFencingToken(
            f"cannot renew live_agent {lease.live_agent_id}: lease token "
            f"{lease.fencing_token} no longer holds the lock"
        )
    expires_at = _aware(now) + timedelta(seconds=lease_seconds)
    row.expires_at = expires_at
    row.updated_at = _aware(now)
    session.add(row)
    session.flush()
    return FencedLease(
        live_agent_id=lease.live_agent_id,
        fencing_token=lease.fencing_token,
        holder=lease.holder,
        priority=lease.priority,
        expires_at=expires_at,
    )
