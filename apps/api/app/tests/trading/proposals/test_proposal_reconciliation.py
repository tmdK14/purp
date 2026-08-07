"""Phase 3A: read-only reconciliation contract tests (DB-backed).

Covers:
* ``ReadOnlyProposalReconciler`` echoes local state with a
  ``reconciliation_not_wired`` mismatch and never contacts a venue;
* ``apply_reconciliation_result`` drives OPEN -> RECONCILING -> resolution using
  the gated reconciliation edges and records ``via_reconciliation=True``;
* resolving into a non-resolution state fails closed.

Reaching OPEN uses the public service functions plus the importable
``proposal_service._apply_transition`` (documented private use).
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
)
from app.trading.execution import proposal_service as ps
from app.trading.execution.proposal_service import (
    ActorType,
    ProposalDraft,
    advance_to_submitting,
    approve_proposal,
    create_proposal,
)
from app.trading.models.proposals import ProposalTransition, TradeProposal
from app.trading.reconciliation.proposal_contract import (
    ProposalReconciliationRequest,
    ProposalReconciliationResult,
    ReadOnlyProposalReconciler,
    apply_reconciliation_result,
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


def _force(session, proposal, target, *, via=False, now=None):
    ps._apply_transition(
        session, proposal, target, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="test_setup", idempotency_key=None,
        now=now or datetime.now(timezone.utc), via_reconciliation=via,
    )
    session.commit()


def _make_open(session, meta, now, key="k1", **overrides) -> TradeProposal:
    p = create_proposal(
        session, draft=make_draft(now, **overrides), meta=meta,
        idempotency_key=key, actor_type=ActorType.USER, actor_id="u1", now=now,
    ).proposal
    approve_proposal(session, risk_decision="ALLOW", proposal=p, actor_type=ActorType.USER,
                     actor_id="u1", idempotency_key=key, now=now)
    advance_to_submitting(session, proposal=p, submission_enabled=True, now=now)
    _force(session, p, ProposalState.OPEN, now=now)
    return p


def _transitions(session, proposal) -> list[ProposalTransition]:
    return list(
        session.exec(
            select(ProposalTransition).where(
                ProposalTransition.proposal_pk == proposal.id
            )
        ).all()
    )


def _result(state: ProposalState) -> ProposalReconciliationResult:
    return ProposalReconciliationResult(
        reconciled_state=state,
        fill_quantity=Decimal(0),
        remaining_quantity=Decimal(0),
        venue_order_status=None,
    )


# --------------------------------------------------------------------------- #
# ReadOnlyProposalReconciler
# --------------------------------------------------------------------------- #
def test_readonly_reconciler_echoes_local_state_never_network():
    req = ProposalReconciliationRequest(
        client_order_id="p7-m-a1-rxxxxxxx-abcdef",
        venue_order_id=None,
        market="ETH",
        market_id=1,
        agent_account_index=None,
        local_state=ProposalState.OPEN,
    )
    result = ReadOnlyProposalReconciler().reconcile(req)
    assert result.reconciled_state is ProposalState.OPEN
    assert result.mismatch_reasons == ("reconciliation_not_wired",)
    assert result.venue_order_status is None
    assert result.fill_quantity == Decimal(0)
    assert result.remaining_quantity == Decimal(0)
    assert result.freshness_at is not None


def test_readonly_reconciler_echoes_various_states():
    for state in (ProposalState.PARTIALLY_FILLED, ProposalState.UNKNOWN):
        req = ProposalReconciliationRequest(
            client_order_id="c", venue_order_id="v", market="ETH",
            market_id=1, agent_account_index=7, local_state=state,
        )
        result = ReadOnlyProposalReconciler().reconcile(req)
        assert result.reconciled_state is state
        assert "reconciliation_not_wired" in result.mismatch_reasons


# --------------------------------------------------------------------------- #
# apply_reconciliation_result
# --------------------------------------------------------------------------- #
def test_apply_open_to_filled_via_gated_edges(session, meta):
    now = datetime.now(timezone.utc)
    p = _make_open(session, meta, now)

    apply_reconciliation_result(session, p, _result(ProposalState.FILLED), now=now)
    session.refresh(p)
    assert p.state == ProposalState.FILLED.value

    recon_transitions = [
        t for t in _transitions(session, p)
        if t.reason_code in ("reconcile_enter", "reconcile_resolve")
    ]
    reasons = {t.reason_code for t in recon_transitions}
    assert reasons == {"reconcile_enter", "reconcile_resolve"}
    # Both reconciliation transitions must be flagged via_reconciliation.
    assert all(t.via_reconciliation is True for t in recon_transitions)
    # The enter step targets RECONCILING; the resolve step targets FILLED.
    enter = next(t for t in recon_transitions if t.reason_code == "reconcile_enter")
    resolve = next(t for t in recon_transitions if t.reason_code == "reconcile_resolve")
    assert enter.new_state == ProposalState.RECONCILING.value
    assert resolve.new_state == ProposalState.FILLED.value


def test_apply_open_to_cancelled(session, meta):
    now = datetime.now(timezone.utc)
    p = _make_open(session, meta, now, key="k1", strategy_run_id="rc")
    apply_reconciliation_result(session, p, _result(ProposalState.CANCELLED), now=now)
    session.refresh(p)
    assert p.state == ProposalState.CANCELLED.value


def test_apply_noop_when_target_equals_current(session, meta):
    now = datetime.now(timezone.utc)
    p = _make_open(session, meta, now)
    before = len(_transitions(session, p))
    apply_reconciliation_result(session, p, _result(ProposalState.OPEN), now=now)
    session.refresh(p)
    assert p.state == ProposalState.OPEN.value
    assert len(_transitions(session, p)) == before  # no transition written


def test_apply_enter_only_when_target_is_reconciling(session, meta):
    now = datetime.now(timezone.utc)
    p = _make_open(session, meta, now)
    apply_reconciliation_result(session, p, _result(ProposalState.RECONCILING), now=now)
    session.refresh(p)
    assert p.state == ProposalState.RECONCILING.value
    enters = [t for t in _transitions(session, p) if t.reason_code == "reconcile_enter"]
    assert len(enters) == 1
    assert enters[0].via_reconciliation is True


def test_apply_non_resolution_target_fails_closed(session, meta):
    now = datetime.now(timezone.utc)
    p = _make_open(session, meta, now)
    # Drive it into RECONCILING first so the failure is on the resolution step.
    _force(session, p, ProposalState.RECONCILING, via=True, now=now)
    # PROPOSED is not a permitted reconciliation resolution.
    with pytest.raises(InvalidProposalTransition):
        apply_reconciliation_result(
            session, p, _result(ProposalState.PROPOSED), now=now
        )


def test_readonly_result_applied_is_a_noop_roundtrip(session, meta):
    """The safe placeholder echoes local state, so applying it changes nothing."""
    now = datetime.now(timezone.utc)
    p = _make_open(session, meta, now)
    req = ProposalReconciliationRequest(
        client_order_id=p.client_order_id, venue_order_id=None, market="ETH",
        market_id=1, agent_account_index=None,
        local_state=ProposalState(p.state),
    )
    result = ReadOnlyProposalReconciler().reconcile(req)
    before = len(_transitions(session, p))
    apply_reconciliation_result(session, p, result, now=now)
    session.refresh(p)
    assert p.state == ProposalState.OPEN.value
    assert len(_transitions(session, p)) == before
