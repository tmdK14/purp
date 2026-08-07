"""Plan 7 Phase 3C — the risk gate on proposal approval.

Approval (manual and autonomous) requires a risk decision of ``ALLOW``; expiry
is checked BEFORE the risk gate. There is no risk bypass. DB-backed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
import app.v1.models  # noqa: F401
import app.trading.models  # noqa: F401

from app.trading.domain.proposal_states import ProposalState
from app.trading.execution.proposal_service import (
    ActorType,
    AutonomyContext,
    ProposalDraft,
    approve_proposal,
    create_proposal,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.venues.lighter.types import MarketMeta

D = Decimal


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    return eng


@pytest.fixture()
def session(engine):
    with Session(engine) as s:
        yield s


@pytest.fixture()
def meta() -> MarketMeta:
    return MarketMeta(
        market_id=1, symbol="ETH", status="active", size_decimals=3,
        price_decimals=2, min_base_amount=D("0.001"), min_quote_amount=D("1"),
        taker_fee=D("0.001"), maker_fee=D("0.001"),
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def make_draft(now: datetime, **overrides) -> ProposalDraft:
    base = dict(
        live_agent_id=1, agent_id=1, strategy_version_id=1, environment="mainnet",
        market="ETH", market_id=1, side="buy", order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME", reduce_only=False, quantity=D("1.5"),
        price=D("100"), stop_price=None, take_profit_price=None, rationale="r",
        confidence=None, generated_at=now, expires_at=now + timedelta(hours=1),
        strategy_run_id="run-1", market_snapshot_id="snap-1", risk_decision_id=None,
        approval_mode="MANUAL", correlation_id="c",
    )
    base.update(overrides)
    return ProposalDraft(**base)


def _proposed(session, meta, now, *, key="k1", **overrides):
    return create_proposal(
        session, draft=make_draft(now, **overrides), meta=meta, idempotency_key=key,
        actor_type=ActorType.USER, actor_id="u1", now=now,
    ).proposal


def _full_autonomy() -> AutonomyContext:
    return AutonomyContext(
        strategy_allows_autonomy=True, risk_decision_allow=True,
        emergency_stop_active=False, reconciliation_healthy=True,
        submission_globally_permitted=True,
    )


# --------------------------------------------------------------------------- #
# Manual approval risk gate
# --------------------------------------------------------------------------- #
def test_allow_approves(session, meta):
    now = _now()
    p = _proposed(session, meta, now)
    approved = approve_proposal(
        session, proposal=p, actor_type=ActorType.USER, actor_id="a",
        idempotency_key="k1", now=now, risk_decision="ALLOW",
    )
    assert approved.state == ProposalState.APPROVED.value


def test_missing_risk_decision_is_blocked(session, meta):
    now = _now()
    p = _proposed(session, meta, now)
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(
            session, proposal=p, actor_type=ActorType.USER, actor_id="a",
            idempotency_key="k1", now=now, risk_decision=None,
        )
    assert exc.value.code is LiveErrorCode.RISK_BLOCKED
    session.refresh(p)
    assert p.state == ProposalState.PROPOSED.value


def test_deny_decision_is_blocked(session, meta):
    now = _now()
    p = _proposed(session, meta, now)
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(
            session, proposal=p, actor_type=ActorType.USER, actor_id="a",
            idempotency_key="k1", now=now, risk_decision="DENY",
        )
    assert exc.value.code is LiveErrorCode.RISK_BLOCKED


def test_halt_decision_raises_risk_halted(session, meta):
    now = _now()
    p = _proposed(session, meta, now)
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(
            session, proposal=p, actor_type=ActorType.USER, actor_id="a",
            idempotency_key="k1", now=now, risk_decision="HALT",
        )
    assert exc.value.code is LiveErrorCode.RISK_HALTED


# --------------------------------------------------------------------------- #
# Expiry precedes the risk gate
# --------------------------------------------------------------------------- #
def test_expired_proposal_is_expired_before_risk_gate(session, meta):
    now = _now()
    p = _proposed(session, meta, now, expires_at=now + timedelta(minutes=5))
    later = now + timedelta(hours=1)
    with pytest.raises(LiveApiError) as exc:
        # Even with NO risk decision, expiry takes precedence.
        approve_proposal(
            session, proposal=p, actor_type=ActorType.USER, actor_id="a",
            idempotency_key="k1", now=later, risk_decision=None,
        )
    assert exc.value.code is LiveErrorCode.PROPOSAL_EXPIRED
    session.refresh(p)
    assert p.state == ProposalState.EXPIRED.value


# --------------------------------------------------------------------------- #
# risk_decision_id binding
# --------------------------------------------------------------------------- #
def test_approval_binds_risk_decision_id(session, meta):
    now = _now()
    p = _proposed(session, meta, now)
    approved = approve_proposal(
        session, proposal=p, actor_type=ActorType.USER, actor_id="a",
        idempotency_key="k1", now=now, risk_decision="ALLOW",
        risk_decision_id="risk_abc123",
    )
    assert approved.risk_decision_id == "risk_abc123"


# --------------------------------------------------------------------------- #
# Autonomous approval + risk gate
# --------------------------------------------------------------------------- #
def test_autonomous_allow_with_full_context_approves(session, meta):
    now = _now()
    p = _proposed(session, meta, now, approval_mode="AUTONOMOUS", key="ka")
    approved = approve_proposal(
        session, proposal=p, actor_type=ActorType.AUTONOMOUS_RUNTIME, actor_id="rt",
        idempotency_key="ka", now=now, risk_decision="ALLOW", autonomy=_full_autonomy(),
    )
    assert approved.state == ProposalState.APPROVED.value


def test_autonomous_allow_with_partial_context_blocked(session, meta):
    import dataclasses

    now = _now()
    p = _proposed(session, meta, now, approval_mode="AUTONOMOUS", key="ka")
    partial = dataclasses.replace(_full_autonomy(), reconciliation_healthy=False)
    with pytest.raises(LiveApiError) as exc:
        approve_proposal(
            session, proposal=p, actor_type=ActorType.AUTONOMOUS_RUNTIME, actor_id="rt",
            idempotency_key="ka", now=now, risk_decision="ALLOW", autonomy=partial,
        )
    assert exc.value.code is LiveErrorCode.AUTONOMY_NOT_ALLOWED
