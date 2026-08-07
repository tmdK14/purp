"""Phase 3A: startup-recovery tests (DB-backed).

Covers bringing non-terminal proposals to a safe state on startup:
* PROPOSED / APPROVED (unexpired) restored, never auto-submitted;
* PROPOSED / APPROVED past expiry -> EXPIRED;
* SUBMITTING -> UNKNOWN (never a blind resubmit);
* UNKNOWN / RECONCILING preserved;
* no new proposal rows are created;
* report counts are correct.

Reaching non-PROPOSED states uses the public service functions plus the
importable ``proposal_service._apply_transition`` (documented private use, the
only supported way to drive synthetic edges the public API does not expose).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
import app.v1.models  # noqa: F401
import app.trading.models  # noqa: F401

from app.trading.domain.proposal_states import (
    InvalidProposalTransition,
    ProposalState,
    assert_proposal_transition,
)
from app.trading.execution import proposal_service as ps
from app.trading.execution.proposal_service import (
    ActorType,
    ProposalDraft,
    advance_to_submitting,
    approve_proposal,
    create_proposal,
    reject_proposal,
)
from app.trading.models.proposals import TradeProposal
from app.trading.recovery.proposal_recovery import (
    ProposalRecoveryReport,
    recover_proposals,
)
from app.venues.lighter.types import MarketMeta


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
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
        price_decimals=2, min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("1"), taker_fee=Decimal("0.001"),
        maker_fee=Decimal("0.001"),
    )


def make_draft(now: datetime, **overrides) -> ProposalDraft:
    base = dict(
        live_agent_id=1, agent_id=1, strategy_version_id=1, environment="mainnet",
        market="ETH", market_id=1, side="buy", order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME", reduce_only=False,
        quantity=Decimal("1.5"), price=Decimal("100"), stop_price=None,
        take_profit_price=None, rationale="r", confidence=None,
        generated_at=now, expires_at=now + timedelta(hours=5),
        strategy_run_id="run-1", market_snapshot_id="snap-1",
        risk_decision_id=None, approval_mode="MANUAL", correlation_id="c",
    )
    base.update(overrides)
    return ProposalDraft(**base)


def _create(session, meta, now, key, **overrides) -> TradeProposal:
    return create_proposal(
        session, draft=make_draft(now, **overrides), meta=meta,
        idempotency_key=key, actor_type=ActorType.USER, actor_id="u1", now=now,
    ).proposal


def _force(session, proposal, target, *, via=False, now=None):
    """Drive one synthetic edge via the service's private transition helper."""
    ps._apply_transition(
        session, proposal, target, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="test_setup", idempotency_key=None,
        now=now or datetime.now(timezone.utc), via_reconciliation=via,
    )
    session.commit()


def _count_proposals(session) -> int:
    return len(list(session.exec(select(TradeProposal)).all()))


def test_recovery_full_matrix(session, meta):
    now0 = datetime.now(timezone.utc)

    # 1. PROPOSED, unexpired.
    p_proposed = _create(session, meta, now0, "k1", strategy_run_id="r1")

    # 2. APPROVED, unexpired.
    p_approved = _create(session, meta, now0, "k2", strategy_run_id="r2")
    approve_proposal(session, risk_decision="ALLOW", proposal=p_approved, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k2", now=now0)

    # 3. PROPOSED, past expiry.
    p_prop_exp = _create(session, meta, now0, "k3", strategy_run_id="r3",
                         expires_at=now0 + timedelta(minutes=1))

    # 4. APPROVED, past expiry (approved while fresh, expires shortly after).
    p_appr_exp = _create(session, meta, now0, "k4", strategy_run_id="r4",
                         expires_at=now0 + timedelta(minutes=1))
    approve_proposal(session, risk_decision="ALLOW", proposal=p_appr_exp, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k4", now=now0)

    # 5. SUBMITTING (via the enabled advance path).
    p_submitting = _create(session, meta, now0, "k5", strategy_run_id="r5")
    approve_proposal(session, risk_decision="ALLOW", proposal=p_submitting, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k5", now=now0)
    advance_to_submitting(session, proposal=p_submitting,
                          submission_enabled=True, now=now0)

    # 6. UNKNOWN (SUBMITTING -> UNKNOWN).
    p_unknown = _create(session, meta, now0, "k6", strategy_run_id="r6")
    approve_proposal(session, risk_decision="ALLOW", proposal=p_unknown, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k6", now=now0)
    advance_to_submitting(session, proposal=p_unknown,
                          submission_enabled=True, now=now0)
    _force(session, p_unknown, ProposalState.UNKNOWN, now=now0)

    # 7. RECONCILING (SUBMITTING -> OPEN -> RECONCILING).
    p_reconciling = _create(session, meta, now0, "k7", strategy_run_id="r7")
    approve_proposal(session, risk_decision="ALLOW", proposal=p_reconciling, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k7", now=now0)
    advance_to_submitting(session, proposal=p_reconciling,
                          submission_enabled=True, now=now0)
    _force(session, p_reconciling, ProposalState.OPEN, now=now0)
    _force(session, p_reconciling, ProposalState.RECONCILING, via=True, now=now0)

    # A terminal (REJECTED) proposal must NOT be scanned.
    p_rejected = _create(session, meta, now0, "k8", strategy_run_id="r8")
    reject_proposal(session, proposal=p_rejected, actor_type=ActorType.USER,
                    actor_id="u1", idempotency_key=None, now=now0)

    before = _count_proposals(session)

    recover_now = now0 + timedelta(hours=1)
    report = recover_proposals(session, submission_enabled=False, now=recover_now)

    assert isinstance(report, ProposalRecoveryReport)
    assert report.scanned == 7  # excludes the terminal REJECTED row
    assert report.proposed_restored == 1
    assert report.approved_restored == 1
    assert report.expired == 2
    assert report.submitting_to_unknown == 1
    assert report.unknown_preserved == 1
    assert report.reconciling_preserved == 1

    # No new proposal rows were created by recovery.
    assert _count_proposals(session) == before

    for p in (p_proposed, p_approved, p_prop_exp, p_appr_exp, p_submitting,
              p_unknown, p_reconciling, p_rejected):
        session.refresh(p)

    assert p_proposed.state == ProposalState.PROPOSED.value
    assert p_approved.state == ProposalState.APPROVED.value
    assert p_prop_exp.state == ProposalState.EXPIRED.value
    assert p_appr_exp.state == ProposalState.EXPIRED.value
    # SUBMITTING must never be assumed placed: it becomes UNKNOWN.
    assert p_submitting.state == ProposalState.UNKNOWN.value
    assert p_unknown.state == ProposalState.UNKNOWN.value
    assert p_reconciling.state == ProposalState.RECONCILING.value
    assert p_rejected.state == ProposalState.REJECTED.value


def test_recovery_never_auto_submits_approved(session, meta):
    now0 = datetime.now(timezone.utc)
    p = _create(session, meta, now0, "k1")
    approve_proposal(session, risk_decision="ALLOW", proposal=p, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k1", now=now0)
    recover_proposals(session, submission_enabled=False, now=now0)
    session.refresh(p)
    # Approved stays approved; it is never advanced toward submission.
    assert p.state == ProposalState.APPROVED.value


def test_unknown_preserved_and_only_leaves_via_reconciliation(session, meta):
    now0 = datetime.now(timezone.utc)
    p = _create(session, meta, now0, "k1")
    approve_proposal(session, risk_decision="ALLOW", proposal=p, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key="k1", now=now0)
    advance_to_submitting(session, proposal=p, submission_enabled=True, now=now0)
    _force(session, p, ProposalState.UNKNOWN, now=now0)

    # Recovery preserves UNKNOWN across repeated runs.
    for _ in range(2):
        recover_proposals(session, submission_enabled=False, now=now0)
        session.refresh(p)
        assert p.state == ProposalState.UNKNOWN.value

    # The only way out of UNKNOWN is reconciliation.
    with pytest.raises(InvalidProposalTransition):
        assert_proposal_transition(ProposalState.UNKNOWN, ProposalState.OPEN)
    with pytest.raises(InvalidProposalTransition):
        assert_proposal_transition(
            ProposalState.UNKNOWN, ProposalState.RECONCILING
        )
    # ... permitted only via reconciliation.
    assert_proposal_transition(
        ProposalState.UNKNOWN, ProposalState.RECONCILING, via_reconciliation=True
    )


def test_recovery_empty_store_is_noop(session):
    report = recover_proposals(session, submission_enabled=False)
    assert report.scanned == 0
    assert report == ProposalRecoveryReport()
