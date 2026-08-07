"""Plan 7 Phase 3D — non-submitting order-intent adapter: validation + no submit."""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.venues.lighter.mainnet_order_intent import (
    MainnetOrderIntentBuilder,
    OrderIntent,
    OrderIntentInvalid,
    PreparedOrderPreview,
)
from app.venues.lighter.precision import BelowVenueMinimum
from app.venues.lighter.types import MarketMeta

BTC = MarketMeta(
    market_id=1, symbol="BTC", status="active",
    size_decimals=5, price_decimals=1,
    min_base_amount=Decimal("0.00020"), min_quote_amount=Decimal("10"),
    taker_fee=Decimal("0"), maker_fee=Decimal("0"),
)


def _intent(**over) -> OrderIntent:
    base = dict(
        market_id=1, symbol="BTC", is_ask=False, order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME", base_amount=Decimal("0.01000"),
        price=Decimal("64000.0"), reduce_only=False, client_order_index=7,
    )
    base.update(over)
    return OrderIntent(**base)


def _build(**over) -> PreparedOrderPreview:
    return MainnetOrderIntentBuilder().build_preview(intent=_intent(**over), meta=BTC)


def test_valid_limit_intent_preview_is_sanitized_and_submission_disabled():
    p = _build()
    assert p.environment == "PRODUCTION"
    assert p.submission_disabled is True
    assert p.signing_domain_chain_id == 466324
    assert p.side == "bid"
    assert p.order_type_code == 0 and p.time_in_force_code == 1
    assert p.base_ticks == 1000  # 0.01000 * 10^5
    assert p.price_ticks == 640000  # 64000.0 * 10^1
    assert p.reduce_only is False


def test_market_order_has_zero_price_and_enforces_base_floor():
    p = _build(order_type="MARKET", time_in_force="IMMEDIATE_OR_CANCEL", price=Decimal("0"))
    assert p.price == "0" and p.price_ticks == 0
    assert p.order_type_code == 1


def test_rejects_unknown_order_type():
    with pytest.raises(OrderIntentInvalid, match="order_type"):
        _build(order_type="ICEBERG")


def test_rejects_unknown_time_in_force():
    with pytest.raises(OrderIntentInvalid, match="time_in_force"):
        _build(time_in_force="FILL_OR_KILL")


def test_rejects_market_mismatch():
    with pytest.raises(OrderIntentInvalid, match="market_id"):
        MainnetOrderIntentBuilder().build_preview(intent=_intent(market_id=2), meta=BTC)


def test_rejects_below_min_base():
    with pytest.raises(BelowVenueMinimum):
        _build(order_type="MARKET", time_in_force="IMMEDIATE_OR_CANCEL",
               price=Decimal("0"), base_amount=Decimal("0.00001"))


def test_rejects_below_min_notional():
    # 0.0002 BTC * 1.0 = 0.0002 notional < min_quote 10
    with pytest.raises(BelowVenueMinimum):
        _build(base_amount=Decimal("0.00020"), price=Decimal("1.0"))


def test_rejects_nonpositive_limit_price():
    with pytest.raises(OrderIntentInvalid, match="price"):
        _build(price=Decimal("0"))


def test_rejects_float_amount():
    # The precision core is Decimal-only; a float must be rejected.
    with pytest.raises((TypeError, ValueError)):
        _build(base_amount=0.01)  # type: ignore[arg-type]


def test_reduce_only_supported_and_serialized():
    p = _build(reduce_only=True)
    assert p.reduce_only is True


def test_adapter_exposes_no_submit_or_sign_surface():
    names = set(dir(MainnetOrderIntentBuilder))
    for forbidden in ("submit", "send_tx", "sendTx", "sign", "sign_tx",
                      "place_order", "create_order", "post", "transmit"):
        assert forbidden not in names
