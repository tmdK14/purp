"""Plan 7 Phase 3C — the risk service (mandate mapping, input assembly, persistence).

Seeds a real LiveAgent + RiskMandateVersion + proposal/reconciliation/heartbeat
rows in an in-memory SQLite database and asserts the service derives limits from
the active mandate, reads live observed values, and persists an append-only
:class:`RiskDecision`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
import app.v1.models  # noqa: F401
import app.trading.models  # noqa: F401

from app.trading.domain.proposal_states import ProposalState
from app.trading.models.immutability import ImmutableRecordError
from app.trading.models.live_agent import LiveAgent, RiskMandateVersion
from app.trading.models.proposals import TradeProposal
from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat
from app.trading.models.risk import RiskDecision
from app.trading.risk.engine import AgentRiskLimits, evaluate_risk
from app.trading.risk.service import (
    agent_limits_from_mandate,
    build_agent_risk_inputs,
    evaluate_agent_risk,
    global_limits_from_settings,
    persist_risk_decision,
)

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


def _settings(**kw) -> SimpleNamespace:
    base = dict(emergency_stop_enabled=False, live_submission_enabled=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _agent(session, environment="mainnet") -> LiveAgent:
    la = LiveAgent(agent_id=1, environment=environment, state="DRAFT")
    session.add(la)
    session.commit()
    session.refresh(la)
    return la


def _mandate(session, live_agent, **overrides) -> RiskMandateVersion:
    base = dict(
        live_agent_id=live_agent.id,
        version_number=1,
        permitted_markets=["ETH", "BTC"],
        max_leverage=D("5"),
        max_position_notional_per_market=D("100000"),
        max_total_deployed_margin=D("50000"),
        max_single_order_notional=D("20000"),
        daily_loss_halt=D("1000"),
        max_drawdown=D("2000"),
        normal_slippage_bps=D("10"),
        max_emergency_slippage_bps=D("50"),
        max_open_positions=3,
        recovery_mode="manual",
    )
    base.update(overrides)
    m = RiskMandateVersion(**base)
    session.add(m)
    session.commit()
    session.refresh(m)
    live_agent.active_mandate_version_id = m.id
    session.add(live_agent)
    session.commit()
    return m


def _proposal(session, live_agent, *, suffix, state, quantity=D("1"), price=None) -> TradeProposal:
    p = TradeProposal(
        proposal_id="prop_" + suffix,
        live_agent_id=live_agent.id,
        agent_id=live_agent.agent_id,
        strategy_version_id=1,
        environment=live_agent.environment,
        market="ETH",
        market_id=1,
        side="buy",
        order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME",
        quantity=quantity,
        price=price,
        client_order_id="coid-" + suffix,
        idempotency_key="idem-" + suffix,
        state=state,
        generated_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        created_at=NOW,
        updated_at=NOW,
    )
    session.add(p)
    session.commit()
    return p


# --------------------------------------------------------------------------- #
# agent_limits_from_mandate
# --------------------------------------------------------------------------- #
def test_agent_limits_from_none_mandate_is_all_unset():
    limits = agent_limits_from_mandate(None)
    assert limits == AgentRiskLimits()
    assert limits.allowed_markets is None
    assert limits.max_order_notional is None


def test_agent_limits_map_mandate_fields(session):
    la = _agent(session)
    m = _mandate(session, la)
    limits = agent_limits_from_mandate(m)
    assert limits.allowed_markets == frozenset({"ETH", "BTC"})
    assert limits.max_order_notional == D("20000")
    assert limits.max_gross_exposure == D("50000")
    assert limits.max_leverage == D("5")
    assert limits.max_concurrent_positions == 3
    assert limits.daily_total_loss_limit == D("1000")
    assert limits.max_drawdown == D("2000")
    assert limits.max_slippage_bps == D("10")


def test_agent_limits_zero_values_become_unset(session):
    la = _agent(session)
    # normal/emergency slippage must satisfy the CHECK (emergency >= normal); use 0/0.
    m = _mandate(
        session, la, max_single_order_notional=D("0"), max_leverage=D("0"),
        max_open_positions=0, normal_slippage_bps=D("0"), max_emergency_slippage_bps=D("0"),
    )
    limits = agent_limits_from_mandate(m)
    assert limits.max_order_notional is None
    assert limits.max_leverage is None
    assert limits.max_concurrent_positions is None
    assert limits.max_slippage_bps is None


def test_empty_permitted_markets_means_any_market(session):
    la = _agent(session)
    m = _mandate(session, la, permitted_markets=[])
    assert agent_limits_from_mandate(m).allowed_markets is None


# --------------------------------------------------------------------------- #
# global_limits_from_settings
# --------------------------------------------------------------------------- #
def test_global_limits_defaults_are_conservative_non_submitting():
    g = global_limits_from_settings(_settings())
    assert g.reconciliation_freshness_s is None
    assert g.worker_heartbeat_max_age_s is None
    assert g.require_account_ready is False
    assert g.require_signer_ready is False


# --------------------------------------------------------------------------- #
# build_agent_risk_inputs
# --------------------------------------------------------------------------- #
def test_build_inputs_reads_counts_health_and_heartbeat(session):
    la = _agent(session)
    _mandate(session, la)
    _proposal(session, la, suffix="ap", state=ProposalState.APPROVED.value)
    _proposal(session, la, suffix="op", state=ProposalState.OPEN.value)
    _proposal(session, la, suffix="pf", state=ProposalState.PARTIALLY_FILLED.value)
    _proposal(session, la, suffix="uk", state=ProposalState.UNKNOWN.value)
    _proposal(session, la, suffix="rc", state=ProposalState.RECONCILING.value)

    session.add(
        ReconciliationRun(
            recon_run_id="recon_x", scope="AGENT", live_agent_id=la.id,
            environment=la.environment, health="DEGRADED",
            started_at=NOW, completed_at=NOW, created_at=NOW,
        )
    )
    session.add(
        WorkerHeartbeat(
            worker="reconciliation", environment=la.environment, status="IDLE",
            last_beat_at=datetime.now(timezone.utc) - timedelta(seconds=5),
        )
    )
    session.commit()

    inputs = build_agent_risk_inputs(session, la, settings=_settings())
    assert inputs.pending_orders == 1  # APPROVED (+SUBMITTING)
    assert inputs.open_positions == 2  # OPEN + PARTIALLY_FILLED
    assert inputs.unknown_orders == 1
    assert inputs.unreconciled_orders == 1  # RECONCILING
    assert inputs.reconciliation_health == "DEGRADED"
    assert inputs.worker_heartbeat_age_s is not None and inputs.worker_heartbeat_age_s >= 0
    assert inputs.agent_limits.max_order_notional == D("20000")


def test_build_inputs_no_recon_run_defaults_healthy(session):
    la = _agent(session)
    inputs = build_agent_risk_inputs(session, la, settings=_settings())
    assert inputs.reconciliation_health == "HEALTHY"
    assert inputs.reconciliation_age_s is None
    assert inputs.worker_heartbeat_age_s is None


def test_build_inputs_reads_proposal_observed_values(session):
    la = _agent(session)
    _mandate(session, la)
    p = _proposal(
        session, la, suffix="live", state=ProposalState.PROPOSED.value,
        quantity=D("2"), price=D("100"),
    )
    inputs = build_agent_risk_inputs(session, la, settings=_settings(), proposal=p, now=NOW)
    assert inputs.market == "ETH"
    assert inputs.order_notional == D("200")
    assert inputs.proposal_expired is False


def test_build_inputs_marks_expired_proposal(session):
    la = _agent(session)
    p = _proposal(session, la, suffix="exp", state=ProposalState.PROPOSED.value)
    later = NOW + timedelta(days=2)
    inputs = build_agent_risk_inputs(session, la, settings=_settings(), proposal=p, now=later)
    assert inputs.proposal_expired is True


def test_evaluate_agent_risk_allows_fresh_agent(session):
    la = _agent(session)
    result = evaluate_agent_risk(session, la, settings=_settings())
    assert result.is_allow is True


def test_evaluate_agent_risk_halts_on_emergency_stop(session):
    la = _agent(session)
    result = evaluate_agent_risk(session, la, settings=_settings(emergency_stop_enabled=True))
    assert result.decision.value == "HALT"


# --------------------------------------------------------------------------- #
# persist_risk_decision (append-only)
# --------------------------------------------------------------------------- #
def test_persist_writes_reason_codes_summary_and_checks(session):
    la = _agent(session)
    result = evaluate_agent_risk(session, la, settings=_settings())
    row = persist_risk_decision(
        session, result, environment="mainnet", live_agent_id=la.id,
        agent_id=la.agent_id, now=NOW,
    )
    session.commit()
    stored = session.get(RiskDecision, row.id)
    assert stored.decision == "ALLOW"
    assert stored.reason_codes == ["OK"]
    assert stored.summary == "All risk checks passed."
    assert stored.checks is not None
    assert stored.risk_decision_id.startswith("risk_")


def test_persisted_decision_is_immutable(session):
    la = _agent(session)
    result = evaluate_agent_risk(session, la, settings=_settings())
    row = persist_risk_decision(
        session, result, environment="mainnet", live_agent_id=la.id, now=NOW
    )
    session.commit()
    row.summary = "tampered"
    session.add(row)
    with pytest.raises(ImmutableRecordError):
        session.commit()


def test_persist_distinct_ids_for_distinct_timestamps(session):
    la = _agent(session)
    result = evaluate_agent_risk(session, la, settings=_settings())
    r1 = persist_risk_decision(
        session, result, environment="mainnet", live_agent_id=la.id, now=NOW
    )
    r2 = persist_risk_decision(
        session, result, environment="mainnet", live_agent_id=la.id,
        now=NOW + timedelta(seconds=1),
    )
    session.commit()
    assert r1.risk_decision_id != r2.risk_decision_id
    rows = session.exec(select(RiskDecision)).all()
    assert len(rows) == 2


def test_persist_with_ttl_sets_expiry(session):
    la = _agent(session)
    result = evaluate_agent_risk(session, la, settings=_settings())
    row = persist_risk_decision(
        session, result, environment="mainnet", live_agent_id=la.id,
        now=NOW, ttl_seconds=60,
    )
    session.commit()
    expected = (NOW + timedelta(seconds=60)).replace(tzinfo=None)
    # SQLite stores naive datetimes; compare on the wall-clock value.
    assert row.expires_at.replace(tzinfo=None) == expected


def test_risk_decision_table_has_no_secret_columns():
    columns = {c.name for c in RiskDecision.__table__.columns}
    for forbidden in ("idempotency_key", "secret", "token", "signature", "private_key", "api_key"):
        assert forbidden not in columns
