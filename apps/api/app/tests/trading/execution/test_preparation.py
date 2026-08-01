"""OrderPreparationGateway: protected LIMIT+IOC preparation, no signing (Plan 2).

Preparation validates and serializes an approved order into a canonical signer
payload and persists the immutable intent + operational venue order at
POLICY_APPROVED. It never signs or submits — the production dependency graph
stops here.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.signer.canonical import canonical_hash
from app.trading.ports.execution import ProtectedOrderViolation
from app.trading.domain.states import OrderState
from app.trading.execution.preparation import (
    OrderPreparationGateway,
    OrderPreparationRequest,
)
from app.trading.models.execution import OrderIntent, VenueOrder
from app.venues.lighter.precision import BelowVenueMinimum, ExceedsApprovedLimit
from app.venues.lighter.types import MarketMeta

from app.tests.trading.execution._support import seed_live_agent


ETH = MarketMeta(
    market_id=0, symbol="ETH", status="active", size_decimals=4, price_decimals=2,
    min_base_amount=Decimal("0.0050"), min_quote_amount=Decimal("10"),
    taker_fee=Decimal("0"), maker_fee=Decimal("0"),
)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        s.exec_driver_sql = getattr(s, "exec_driver_sql", None)
        yield s


def _request(ctx, **over) -> OrderPreparationRequest:
    base = dict(
        live_agent_id=ctx.live_agent_id,
        venue_account_index=ctx.venue_account_index,
        api_key_index=7,
        strategy_version_id=ctx.strategy_version_id,
        mandate_version_id=ctx.mandate_version_id,
        effective_risk_authorization_id=ctx.effective_risk_authorization_id,
        market="ETH",
        market_id=0,
        side="buy",
        reduce_only=False,
        quantity=Decimal("0.5000"),
        limit_price=Decimal("2005.00"),
        slippage_bps=Decimal("25"),
        expected_pre_position=Decimal("0"),
        max_post_position=Decimal("1.0"),
        max_notional=Decimal("5000"),
        order_expiry_ms=1922000000000,
        nonce=42,
        environment="testnet",
        idempotency_key="idem-1",
        correlation_id="corr-1",
    )
    base.update(over)
    return OrderPreparationRequest(**base)


def test_prepare_persists_intent_and_venue_order_at_policy_approved(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    prepared = gw.prepare(session, _request(ctx), market_meta=ETH)

    intent = session.get(OrderIntent, prepared.order_intent_id)
    order = session.get(VenueOrder, prepared.venue_order_id)
    assert intent is not None and order is not None
    assert order.state == OrderState.POLICY_APPROVED.value
    assert intent.order_type == "marketable_limit"
    assert intent.client_order_index == 1  # first for this subaccount
    # payload hash stored matches the returned canonical payload
    assert order.payload_hash == canonical_hash(prepared.canonical_payload)
    # LIMIT + IOC enforced in the payload
    assert prepared.canonical_payload.order_type == 0
    assert prepared.canonical_payload.time_in_force == 0


def test_prepare_quantizes_buy_limit_down_and_size_down(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    # price 2005.017 must round DOWN to 2005.01 (price_decimals 2); size 0.50009 → 0.5000
    prepared = gw.prepare(
        session,
        _request(ctx, limit_price=Decimal("2005.017"), quantity=Decimal("0.50009")),
        market_meta=ETH,
    )
    intent = session.get(OrderIntent, prepared.order_intent_id)
    assert intent.limit_price == Decimal("2005.01")
    assert intent.quantity == Decimal("0.5000")
    assert prepared.canonical_payload.price_ticks == 200501
    assert prepared.canonical_payload.base_amount_ticks == 5000


def test_prepare_reduce_only_sell_exit(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    prepared = gw.prepare(
        session,
        _request(
            ctx, side="sell", reduce_only=True,
            expected_pre_position=Decimal("0.5"), quantity=Decimal("0.5"),
            limit_price=Decimal("1995.00"),
        ),
        market_meta=ETH,
    )
    assert prepared.canonical_payload.reduce_only is True
    assert prepared.canonical_payload.is_ask is True


def test_prepare_rejects_reduce_only_reversal(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    with pytest.raises(ProtectedOrderViolation):
        gw.prepare(
            session,
            _request(
                ctx, side="sell", reduce_only=True,
                expected_pre_position=Decimal("0.3"), quantity=Decimal("0.5"),
            ),
            market_meta=ETH,
        )


def test_prepare_rejects_over_notional_cap(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    with pytest.raises(ExceedsApprovedLimit):
        gw.prepare(
            session,
            _request(ctx, quantity=Decimal("0.5"), limit_price=Decimal("2005"),
                     max_notional=Decimal("100")),  # 0.5*2005 = 1002.5 > 100
            market_meta=ETH,
        )


def test_prepare_rejects_below_venue_minimum(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    with pytest.raises(BelowVenueMinimum):
        gw.prepare(
            session,
            _request(ctx, quantity=Decimal("0.0010")),  # < min_base 0.005
            market_meta=ETH,
        )


def test_prepare_rejects_float_quantity_at_boundary(session):
    ctx = seed_live_agent(session)
    with pytest.raises(TypeError):
        _request(ctx, quantity=0.5)  # float rejected constructing the request


def test_prepare_is_idempotent_on_client_order_index_progression(session):
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    p1 = gw.prepare(session, _request(ctx, idempotency_key="a"), market_meta=ETH)
    p2 = gw.prepare(session, _request(ctx, idempotency_key="b"), market_meta=ETH)
    i1 = session.get(OrderIntent, p1.order_intent_id)
    i2 = session.get(OrderIntent, p2.order_intent_id)
    assert {i1.client_order_index, i2.client_order_index} == {1, 2}


def test_prepare_does_not_sign_or_submit(session):
    """Preparation must not require a signer; it only builds the payload."""
    ctx = seed_live_agent(session)
    gw = OrderPreparationGateway()
    prepared = gw.prepare(session, _request(ctx), market_meta=ETH)
    order = session.get(VenueOrder, prepared.venue_order_id)
    # Never advanced past POLICY_APPROVED; no venue_order_index, not submitted.
    assert order.state == OrderState.POLICY_APPROVED.value
    assert order.venue_order_index is None
    assert order.submitted_at is None
