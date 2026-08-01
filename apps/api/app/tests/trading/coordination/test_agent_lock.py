"""TDD coverage for per-agent workflow serialization (Plan 2, Task 7).

These tests pin the guarantees of the fenced, priority-aware workflow lock:

* **Serialization.** One active workflow per agent: a second acquire on an
  unexpired, equal-priority lease is refused.
* **Priority preemption.** A strictly higher priority (emergency, revocation)
  takes the lock from a lower one; equal priority does not.
* **Fencing.** Every successful acquire increments a monotonic token. A holder
  that lost the lock -- to expiry or preemption -- fails ``validate`` and so
  cannot write after the fact (the worker-crash case).
* **Lease lifecycle.** ``validate`` passes for the holder before expiry and
  fails after; ``release`` is only for the token holder; ``renew`` extends the
  window without moving the token; the token never resets across acquires.

The pattern is the repo standard: an in-memory SQLite engine with
``SQLModel.metadata.create_all`` and a seeded strategy_agent -> live_agent
parent chain, mirroring the execution-ledger tests.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

# Importing the app models registers every referenced table in the shared
# metadata so ``create_all`` can build the lock table and its foreign key.
import app.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import StrategyAgent
from app.trading.coordination import (
    FencedLease,
    LockUnavailable,
    StaleFencingToken,
    WorkflowPriority,
    acquire,
    can_preempt,
    release,
    renew,
    validate,
)
from app.trading.models import AgentWorkflowLock, LiveAgent  # noqa: F401


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


def _seed_agent(session: Session, *, owner: str = "0xabc", subaccount: int = 11) -> int:
    """Create the strategy_agent -> live_agent parent chain; return live_agent id."""
    sa = StrategyAgent(owner_address=owner)
    session.add(sa)
    session.commit()
    session.refresh(sa)

    agent = LiveAgent(
        agent_id=sa.id, environment="testnet", venue_account_index=subaccount
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent.id


# --------------------------------------------------------------------------- #
# priority helper
# --------------------------------------------------------------------------- #
def test_priority_ordering_and_preempt_helper():
    assert WorkflowPriority.FEE_COLLECTION < WorkflowPriority.NORMAL_STRATEGY
    assert WorkflowPriority.NORMAL_STRATEGY < WorkflowPriority.RECONCILIATION
    assert WorkflowPriority.RECONCILIATION < WorkflowPriority.REVOCATION
    assert WorkflowPriority.REVOCATION < WorkflowPriority.EMERGENCY
    # strictly-higher preempts; equal does not.
    assert can_preempt(WorkflowPriority.EMERGENCY, WorkflowPriority.NORMAL_STRATEGY)
    assert not can_preempt(
        WorkflowPriority.NORMAL_STRATEGY, WorkflowPriority.NORMAL_STRATEGY
    )
    assert not can_preempt(
        WorkflowPriority.NORMAL_STRATEGY, WorkflowPriority.EMERGENCY
    )


# --------------------------------------------------------------------------- #
# emergency preempts normal, fencing the normal holder
# --------------------------------------------------------------------------- #
def test_emergency_preempts_normal_and_fences_it(session):
    agent_id = _seed_agent(session)
    now = _now()

    normal = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-normal",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
    )
    emergency = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-emergency",
        priority=WorkflowPriority.EMERGENCY,
        now=now,
    )

    # The emergency lease holds a strictly higher fencing token.
    assert emergency.fencing_token > normal.fencing_token
    # The emergency holder validates fine.
    validate(session, emergency, now)
    # The normal holder is now fenced: it cannot write after losing the lock.
    with pytest.raises(StaleFencingToken):
        validate(session, normal, now)


def test_priority_order_emergency_over_normal(session):
    """Model the plan's ``["emergency","normal"]`` outcome: emergency wins."""
    agent_id = _seed_agent(session)
    now = _now()

    tokens: dict[str, FencedLease] = {}
    for kind in ("normal", "emergency"):
        priority = (
            WorkflowPriority.NORMAL_STRATEGY
            if kind == "normal"
            else WorkflowPriority.EMERGENCY
        )
        tokens[kind] = acquire(
            session,
            live_agent_id=agent_id,
            holder=f"worker-{kind}",
            priority=priority,
            now=now,
        )

    assert tokens["emergency"].fencing_token > tokens["normal"].fencing_token
    with pytest.raises(StaleFencingToken):
        validate(session, tokens["normal"], now)
    validate(session, tokens["emergency"], now)


# --------------------------------------------------------------------------- #
# serialization: one active workflow per agent
# --------------------------------------------------------------------------- #
def test_same_priority_second_acquire_on_unexpired_lease_is_refused(session):
    agent_id = _seed_agent(session)
    now = _now()

    acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-a",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
    )
    with pytest.raises(LockUnavailable):
        acquire(
            session,
            live_agent_id=agent_id,
            holder="worker-b",
            priority=WorkflowPriority.NORMAL_STRATEGY,
            now=now,
        )


def test_one_active_workflow_per_agent(session):
    """While an unexpired normal lease is held, another normal acquire fails."""
    agent_id = _seed_agent(session)
    now = _now()
    lease = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-1",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
        lease_seconds=30,
    )
    validate(session, lease, now + timedelta(seconds=10))
    with pytest.raises(LockUnavailable):
        acquire(
            session,
            live_agent_id=agent_id,
            holder="worker-2",
            priority=WorkflowPriority.NORMAL_STRATEGY,
            now=now + timedelta(seconds=10),
        )


# --------------------------------------------------------------------------- #
# expiry
# --------------------------------------------------------------------------- #
def test_expired_lease_reacquired_by_equal_or_lower_priority(session):
    agent_id = _seed_agent(session)
    now = _now()
    old = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-old",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
        lease_seconds=30,
    )
    later = now + timedelta(seconds=31)
    # A lower priority can take an EXPIRED lease.
    new = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-new",
        priority=WorkflowPriority.FEE_COLLECTION,
        now=later,
        lease_seconds=30,
    )
    assert new.fencing_token > old.fencing_token
    with pytest.raises(StaleFencingToken):
        validate(session, old, later)
    validate(session, new, later)


def test_validate_passes_before_expiry_fails_after(session):
    agent_id = _seed_agent(session)
    now = _now()
    lease = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
        lease_seconds=30,
    )
    validate(session, lease, now + timedelta(seconds=29))
    with pytest.raises(StaleFencingToken):
        validate(session, lease, now + timedelta(seconds=30))


# --------------------------------------------------------------------------- #
# worker crash / fencing
# --------------------------------------------------------------------------- #
def test_worker_crash_cannot_write_after_losing_lease(session):
    """A crashed worker's lease is fenced once a new acquire bumps the token."""
    agent_id = _seed_agent(session)
    now = _now()
    crashed = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-crashed",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
        lease_seconds=30,
    )
    # The worker "crashes"; its lease expires and another acquires.
    later = now + timedelta(seconds=31)
    successor = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-successor",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=later,
    )
    assert successor.fencing_token > crashed.fencing_token
    # The crashed worker comes back and tries to write: it is fenced out.
    with pytest.raises(StaleFencingToken):
        validate(session, crashed, later)


# --------------------------------------------------------------------------- #
# release
# --------------------------------------------------------------------------- #
def test_release_only_by_token_holder_then_reacquire_increments(session):
    agent_id = _seed_agent(session)
    now = _now()
    first = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-1",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
    )
    # Preempt so ``first`` is no longer the holder, then it may not release.
    second = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-2",
        priority=WorkflowPriority.EMERGENCY,
        now=now,
    )
    with pytest.raises(StaleFencingToken):
        release(session, first, now)

    # The real holder releases, and a re-acquire keeps incrementing (no reset).
    release(session, second, now)
    third = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-3",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
    )
    assert third.fencing_token > second.fencing_token > first.fencing_token


# --------------------------------------------------------------------------- #
# renew
# --------------------------------------------------------------------------- #
def test_renew_extends_expiry_without_changing_token(session):
    agent_id = _seed_agent(session)
    now = _now()
    lease = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
        lease_seconds=30,
    )
    at = now + timedelta(seconds=20)
    renewed = renew(session, lease, at, lease_seconds=30)
    assert renewed.fencing_token == lease.fencing_token
    assert renewed.expires_at > lease.expires_at
    # The renewed window pushes validity past the original expiry.
    validate(session, renewed, now + timedelta(seconds=40))


def test_renew_with_stale_token_raises(session):
    agent_id = _seed_agent(session)
    now = _now()
    lease = acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-1",
        priority=WorkflowPriority.NORMAL_STRATEGY,
        now=now,
    )
    # A higher priority preempts, bumping the token.
    acquire(
        session,
        live_agent_id=agent_id,
        holder="worker-2",
        priority=WorkflowPriority.EMERGENCY,
        now=now,
    )
    with pytest.raises(StaleFencingToken):
        renew(session, lease, now)


# --------------------------------------------------------------------------- #
# lock row is mutable operational state (not immutability-guarded)
# --------------------------------------------------------------------------- #
def test_lock_row_is_not_immutability_guarded(session):
    from app.trading.models.immutability import IMMUTABLE_MODELS

    assert AgentWorkflowLock not in IMMUTABLE_MODELS
