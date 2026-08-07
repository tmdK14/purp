"""Tests for :func:`app.trading.risk.context_adapter.build_risk_input`.

Seeds a real live agent plus execution-ledger rows in an in-memory SQLite
database and asserts the adapter reports the correct current position, open-count,
outstanding-UNKNOWN and reconciliation-freshness signals, and that eligibility /
notification fail closed by default.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401  (register tables)
from app.tests.trading.execution._support import seed_live_agent
from app.trading.domain.states import AgentState, OrderState
from app.trading.models.execution import (
    OrderIntent,
    ReconciliationIncident,
    VenueOrder,
)
from app.trading.models.live_agent import LiveAgent
from app.trading.risk import EffectiveLimits, build_risk_input
from purp_trading_core.mandate import MandateSpec

D = Decimal
NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _mandate() -> MandateSpec:
    return MandateSpec(
        permitted_markets=("ETH",),
        max_leverage=D("5"),
        max_position_notional_per_market=D("100000"),
        max_total_deployed_margin=D("50000"),
        max_single_order_notional=D("20000"),
        max_open_positions=3,
        daily_loss_halt=D("1000"),
        max_drawdown=D("2000"),
        normal_slippage_bps=D("10"),
        max_emergency_slippage_bps=D("50"),
        recovery_mode="manual",
    )


def _limits() -> EffectiveLimits:
    return EffectiveLimits(
        leverage=D("5"),
        position_notional=D("100000"),
        order_notional=D("20000"),
        total_margin=D("50000"),
    )


def _filled_order(
    session, ctx, *, coid, side, market_id, filled, state=OrderState.FILLED
):
    intent = OrderIntent(
        live_agent_id=ctx.live_agent_id,
        venue_account_index=ctx.venue_account_index,
        strategy_version_id=ctx.strategy_version_id,
        mandate_version_id=ctx.mandate_version_id,
        effective_risk_authorization_id=ctx.effective_risk_authorization_id,
        market="ETH",
        market_id=market_id,
        side=side,
        reduce_only=False,
        quantity=D("1"),
        limit_price=D("2000"),
        slippage_bps=D("10"),
        expected_pre_position=D("0"),
        max_post_position=D("10"),
        client_order_index=coid,
        order_expiry_ms=1922000000000,
        idempotency_key=f"i-{coid}",
        correlation_id="c",
        environment="testnet",
    )
    session.add(intent)
    session.flush()
    order = VenueOrder(
        order_intent_id=intent.id,
        live_agent_id=ctx.live_agent_id,
        venue_account_index=ctx.venue_account_index,
        client_order_index=coid,
        state=state.value,
        payload_hash="h",
        cumulative_filled_qty=filled,
    )
    session.add(order)
    session.flush()
    return order


def _build(session, ctx, **overrides):
    agent = session.get(LiveAgent, ctx.live_agent_id)
    kwargs = dict(
        market="ETH",
        market_id=0,
        side="buy",
        order_type="marketable_limit",
        reduce_only=False,
        quantity=D("1"),
        limit_price=D("2000"),
        slippage_bps=D("5"),
        expected_pre_position=D("0"),
        max_post_position=D("10"),
        execution_mode="normal",
        mandate_spec=_mandate(),
        effective_limits=_limits(),
        nav=D("10000"),
        day_start_nav=D("10000"),
        peak_nav=D("10000"),
        deployed_margin=D("0"),
        now=NOW,
    )
    kwargs.update(overrides)
    return build_risk_input(session, agent, **kwargs)


def test_current_position_and_open_count(session):
    ctx = seed_live_agent(session)
    # ETH (market_id 0): +3 buy and -1 sell -> net +2. BTC (market_id 1): +5.
    _filled_order(session, ctx, coid=1, side="buy", market_id=0, filled=D("3"))
    _filled_order(session, ctx, coid=2, side="sell", market_id=0, filled=D("1"))
    _filled_order(session, ctx, coid=3, side="buy", market_id=1, filled=D("5"))
    session.commit()

    ri = _build(session, ctx, market="ETH", market_id=0)
    assert ri.current_market_position == D("2")
    assert ri.open_positions_count == 2


def test_unfilled_orders_do_not_count(session):
    ctx = seed_live_agent(session)
    # A submitted-but-unfilled order contributes nothing to the local position.
    _filled_order(
        session, ctx, coid=1, side="buy", market_id=0, filled=D("0"),
        state=OrderState.SUBMITTED,
    )
    session.commit()

    ri = _build(session, ctx, market_id=0)
    assert ri.current_market_position == D("0")
    assert ri.open_positions_count == 0


def test_unknown_order_flag(session):
    ctx = seed_live_agent(session)
    _filled_order(
        session, ctx, coid=1, side="buy", market_id=0, filled=D("0"),
        state=OrderState.UNKNOWN,
    )
    session.commit()

    ri = _build(session, ctx)
    assert ri.unknown_orders_present is True


def test_no_unknown_orders(session):
    ctx = seed_live_agent(session)
    _filled_order(session, ctx, coid=1, side="buy", market_id=0, filled=D("1"))
    session.commit()

    ri = _build(session, ctx)
    assert ri.unknown_orders_present is False


def test_reconciliation_fresh_by_default(session):
    ctx = seed_live_agent(session)
    session.commit()
    ri = _build(session, ctx)
    assert ri.reconciliation_fresh is True


def test_unresolved_critical_incident_makes_stale(session):
    ctx = seed_live_agent(session)
    session.add(
        ReconciliationIncident(
            live_agent_id=ctx.live_agent_id,
            venue_account_index=ctx.venue_account_index,
            reason="POSITION_MISMATCH",
            severity="critical",
            resolved=False,
        )
    )
    session.commit()
    ri = _build(session, ctx)
    assert ri.reconciliation_fresh is False


def test_resolved_incident_stays_fresh(session):
    ctx = seed_live_agent(session)
    session.add(
        ReconciliationIncident(
            live_agent_id=ctx.live_agent_id,
            venue_account_index=ctx.venue_account_index,
            reason="POSITION_MISMATCH",
            severity="critical",
            resolved=True,
            resolution="reconciled",
            resolved_at=NOW,
        )
    )
    session.commit()
    ri = _build(session, ctx)
    assert ri.reconciliation_fresh is True


def test_eligibility_and_notification_fail_closed(session):
    ctx = seed_live_agent(session)
    session.commit()
    ri = _build(session, ctx)
    assert ri.eligibility_ok is False
    assert ri.notification_ready is False


def test_injected_eligibility_and_notification(session):
    ctx = seed_live_agent(session)
    session.commit()
    ri = _build(session, ctx, eligibility_ok=True, notification_ready=True)
    assert ri.eligibility_ok is True
    assert ri.notification_ready is True


def test_state_gates_from_agent_state(session):
    ctx = seed_live_agent(session)
    agent = session.get(LiveAgent, ctx.live_agent_id)
    agent.state = AgentState.HALTED.value
    session.add(agent)
    session.commit()
    ri = _build(session, ctx)
    assert ri.halted is True
    assert ri.revoked is False


def test_is_risk_increasing_defaults_from_reduce_only(session):
    ctx = seed_live_agent(session)
    session.commit()
    increasing = _build(session, ctx, reduce_only=False)
    decreasing = _build(session, ctx, reduce_only=True)
    assert increasing.is_risk_increasing is True
    assert decreasing.is_risk_increasing is False
