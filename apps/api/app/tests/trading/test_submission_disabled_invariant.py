"""Plan 7 — the submission-disabled invariant is enforced end to end.

Global submission is off by default, the launch aggregate reports the
``submission_disabled`` gate as PASS, and the ONLY runtime path toward SUBMITTING
(:func:`advance_to_submitting`) refuses to advance an APPROVED proposal while
submission is disabled, raising ``SubmissionDisabledError``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.config import Settings, settings
from app.ops.launch_readiness import build_launch_gates
from app.ops.production_readiness import PASS
from app.trading.domain.proposal_states import ProposalState
from app.trading.execution.proposal_service import (
    ActorType,
    SubmissionDisabledError,
    _apply_transition,
    advance_to_submitting,
)
from app.trading.models.proposals import TradeProposal

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _approved_proposal(session: Session) -> TradeProposal:
    from decimal import Decimal

    p = TradeProposal(
        proposal_id="pid-1",
        live_agent_id=1,
        agent_id=1,
        strategy_version_id=1,
        environment="mainnet",
        market="ETH-USD",
        market_id=1,
        side="buy",
        order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME",
        quantity=Decimal("1"),
        price=Decimal("100"),
        client_order_id="coid-1",
        idempotency_key="idem-1",
        state=ProposalState.PROPOSED.value,
        expires_at=NOW + timedelta(hours=1),
    )
    session.add(p)
    session.commit()
    session.refresh(p)
    # Move PROPOSED -> APPROVED through the audited transition helper.
    _apply_transition(
        session, p, ProposalState.APPROVED,
        actor_type=ActorType.USER, actor_id="tester",
        reason_code="manual_approval", idempotency_key=None, now=NOW,
    )
    session.commit()
    session.refresh(p)
    return p


def test_submission_disabled_by_default():
    # The Phase-1 default (also pinned by the trading conftest) is submission OFF.
    assert settings.live_submission_enabled is False
    assert Settings(environment="development").live_submission_enabled is False


def test_launch_submission_disabled_gate_passes():
    gates = {c.name: c for c in build_launch_gates(Settings(environment="development"),
                                                   observations={})}
    assert gates["submission_disabled"].status == PASS


def test_advance_to_submitting_is_hard_blocked():
    engine = _engine()
    with Session(engine) as session:
        proposal = _approved_proposal(session)
        assert proposal.state == ProposalState.APPROVED.value

        with pytest.raises(SubmissionDisabledError):
            advance_to_submitting(session, proposal=proposal, submission_enabled=False)

        # The proposal never left APPROVED (the block is before any state change).
        session.refresh(proposal)
        assert proposal.state == ProposalState.APPROVED.value
