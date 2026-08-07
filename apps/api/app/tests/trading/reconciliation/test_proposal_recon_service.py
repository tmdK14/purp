"""Plan 7 Phase 3E — the read-only proposal reconciliation service.

Uses a synthetic reconciler returning chosen ``ProposalReconciliationResult``s to
drive every transition class, health outcome, and the append-only run record.
Proposals are driven to OPEN/UNKNOWN through the real proposal service plus the
documented ``_apply_transition`` seam.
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

from app.trading.domain.proposal_states import ProposalState
from app.trading.execution import proposal_service as ps
from app.trading.execution.proposal_service import (
    ActorType,
    ProposalDraft,
    advance_to_submitting,
    approve_proposal,
    create_proposal,
)
from app.trading.models.immutability import ImmutableRecordError
from app.trading.models.live_agent import LiveAgent
from app.trading.models.reconciliation import ReconciliationRun
from app.trading.reconciliation.proposal_contract import (
    ProposalReconciliationResult,
    ReadOnlyProposalReconciler,
)
from app.trading.reconciliation.proposal_recon_service import (
    AGENT_RECON_STATES,
    reconcile_agent,
)
from app.venues.lighter.types import MarketMeta

D = Decimal
NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)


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


@pytest.fixture()
def agent(session) -> LiveAgent:
    la = LiveAgent(agent_id=1, environment="mainnet", state="DRAFT", venue_account_index=7)
    session.add(la)
    session.commit()
    session.refresh(la)
    return la


class FixedReconciler:
    """Returns one chosen result for every request, tracking read calls."""

    def __init__(self, result: ProposalReconciliationResult):
        self.result = result
        self.calls = 0

    def reconcile(self, request):
        self.calls += 1
        return self.result


def _result(state, *, fill=D(0), remaining=D(0), reasons=(), freshness_at=NOW):
    return ProposalReconciliationResult(
        reconciled_state=state, fill_quantity=fill, remaining_quantity=remaining,
        venue_order_status=None, mismatch_reasons=tuple(reasons), freshness_at=freshness_at,
    )


def _draft(agent, now, **overrides) -> ProposalDraft:
    base = dict(
        live_agent_id=agent.id, agent_id=agent.agent_id, strategy_version_id=1,
        environment=agent.environment, market="ETH", market_id=1, side="buy",
        order_type="LIMIT", time_in_force="GOOD_TILL_TIME", reduce_only=False,
        quantity=D("1.5"), price=D("100"), stop_price=None, take_profit_price=None,
        rationale="r", confidence=None, generated_at=now,
        expires_at=now + timedelta(hours=5), strategy_run_id="run-1",
        market_snapshot_id="snap-1", risk_decision_id=None, approval_mode="MANUAL",
        correlation_id="c",
    )
    base.update(overrides)
    return ProposalDraft(**base)


def _make_open(session, agent, meta, now, *, key="k1", **overrides):
    p = create_proposal(
        session, draft=_draft(agent, now, **overrides), meta=meta, idempotency_key=key,
        actor_type=ActorType.USER, actor_id="u1", now=now,
    ).proposal
    approve_proposal(
        session, proposal=p, actor_type=ActorType.USER, actor_id="u1",
        idempotency_key=key, now=now, risk_decision="ALLOW",
    )
    advance_to_submitting(session, proposal=p, submission_enabled=True, now=now)
    ps._apply_transition(
        session, p, ProposalState.OPEN, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="test_setup", idempotency_key=None, now=now,
    )
    session.commit()
    return p


def _make_unknown(session, agent, meta, now, *, key="ku", **overrides):
    p = _make_open(session, agent, meta, now, key=key, **overrides)
    ps._apply_transition(
        session, p, ProposalState.UNKNOWN, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="lost_state", idempotency_key=None, now=now,
    )
    session.commit()
    return p


# --------------------------------------------------------------------------- #
# Transition classes
# --------------------------------------------------------------------------- #
def test_open_to_filled(session, agent, meta):
    p = _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.FILLED))
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    session.refresh(p)
    assert p.state == ProposalState.FILLED.value
    assert run.orders_checked == 1
    assert run.mismatches_count == 1
    assert run.health == "DEGRADED"
    assert rec.calls == 1


def test_open_to_cancelled(session, agent, meta):
    p = _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.CANCELLED))
    reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    session.refresh(p)
    assert p.state == ProposalState.CANCELLED.value


def test_unknown_found_open(session, agent, meta):
    p = _make_unknown(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.OPEN))
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    session.refresh(p)
    assert p.state == ProposalState.OPEN.value
    assert run.mismatches_count == 1


def test_unknown_found_filled(session, agent, meta):
    p = _make_unknown(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.FILLED))
    reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    session.refresh(p)
    assert p.state == ProposalState.FILLED.value


def test_partial_fill(session, agent, meta):
    p = _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(
        _result(ProposalState.PARTIALLY_FILLED, fill=D("0.5"), remaining=D("1.0"))
    )
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    session.refresh(p)
    assert p.state == ProposalState.PARTIALLY_FILLED.value
    assert run.mismatches[0]["fill_quantity"] == "0.5"


# --------------------------------------------------------------------------- #
# Insufficient evidence: UNKNOWN preserved, STALE health.
# --------------------------------------------------------------------------- #
def test_unknown_not_found_stays_unknown_via_readonly_reconciler(session, agent, meta):
    p = _make_unknown(session, agent, meta, NOW)
    run = reconcile_agent(
        session, live_agent=agent, reconciler=ReadOnlyProposalReconciler(), now=NOW
    )
    session.refresh(p)
    assert p.state == ProposalState.UNKNOWN.value  # preserved: no venue evidence
    assert run.health == "STALE"
    assert run.unknown_count == 1
    assert run.mismatches_count == 0


# --------------------------------------------------------------------------- #
# Health outcomes
# --------------------------------------------------------------------------- #
def test_health_healthy_when_matched(session, agent, meta):
    _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.OPEN, freshness_at=NOW))
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    assert run.health == "HEALTHY"
    assert run.mismatches_count == 0


def test_health_degraded_when_mismatch(session, agent, meta):
    _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.FILLED, freshness_at=NOW))
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    assert run.health == "DEGRADED"


def test_health_stale_when_freshness_beyond_budget(session, agent, meta):
    _make_open(session, agent, meta, NOW)
    stale = NOW - timedelta(seconds=1000)
    rec = FixedReconciler(_result(ProposalState.OPEN, freshness_at=stale))
    run = reconcile_agent(
        session, live_agent=agent, reconciler=rec, now=NOW, freshness_budget_s=300
    )
    assert run.health == "STALE"


# --------------------------------------------------------------------------- #
# Idempotency / append-only / no venue mutation
# --------------------------------------------------------------------------- #
def test_reconciling_twice_is_safe_and_creates_distinct_runs(session, agent, meta):
    _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.OPEN, freshness_at=NOW))
    r1 = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    r2 = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    assert r1.recon_run_id != r2.recon_run_id
    runs = session.exec(select(ReconciliationRun)).all()
    assert len(runs) == 2


def test_run_record_is_append_only(session, agent, meta):
    _make_open(session, agent, meta, NOW)
    rec = FixedReconciler(_result(ProposalState.OPEN, freshness_at=NOW))
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    run.health = "HALTED"
    session.add(run)
    with pytest.raises(ImmutableRecordError):
        session.commit()


def test_terminal_proposals_are_not_reconciled(session, agent, meta):
    # A resolved proposal is outside AGENT_RECON_STATES and never read.
    p = _make_open(session, agent, meta, NOW)
    ps._apply_transition(
        session, p, ProposalState.CANCELLED, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="done", idempotency_key=None, now=NOW,
    )
    session.commit()
    assert ProposalState.CANCELLED.value not in AGENT_RECON_STATES
    rec = FixedReconciler(_result(ProposalState.OPEN, freshness_at=NOW))
    run = reconcile_agent(session, live_agent=agent, reconciler=rec, now=NOW)
    assert run.orders_checked == 0
    assert rec.calls == 0
