"""Tests for deterministic non-submitting position sizing (Plan 7, Phase 3B)."""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.schemas.strategy_spec import PositionSizing, SizingMethod
from app.trading.strategy.sizing import (
    DEFAULT_REFERENCE_EQUITY_USD,
    compute_quantity,
)
from app.venues.lighter.types import MarketMeta


def _meta(size_decimals: int = 3, min_base: str = "0.001") -> MarketMeta:
    return MarketMeta(
        market_id=2,
        symbol="ETH",
        status="active",
        size_decimals=size_decimals,
        price_decimals=2,
        min_base_amount=Decimal(min_base),
        min_quote_amount=Decimal("1"),
        taker_fee=Decimal("0.0005"),
        maker_fee=Decimal("0.0002"),
    )


def test_default_reference_equity_is_1000_decimal():
    assert DEFAULT_REFERENCE_EQUITY_USD == Decimal("1000")
    assert isinstance(DEFAULT_REFERENCE_EQUITY_USD, Decimal)


def test_fixed_notional_quantized_down():
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=50.0)
    qty = compute_quantity(sizing, price=Decimal("100"), meta=_meta())
    # 50 / 100 = 0.5, quantized to 3 decimals.
    assert qty == Decimal("0.5")
    assert qty.as_tuple().exponent == -3
    assert isinstance(qty, Decimal)


def test_fixed_notional_rounds_down_not_up():
    # 55 / 300 = 0.18333..., quantized DOWN at 3 decimals -> 0.183.
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=55.0)
    qty = compute_quantity(sizing, price=Decimal("300"), meta=_meta())
    assert qty == Decimal("0.183")


def test_fixed_fraction_uses_reference_equity():
    sizing = PositionSizing(method=SizingMethod.fixed_fraction, fraction=0.02)
    # 0.02 * 1000 = 20 notional; 20 / 100 = 0.2.
    qty = compute_quantity(sizing, price=Decimal("100"), meta=_meta())
    assert qty == Decimal("0.2")


def test_fixed_fraction_honors_custom_reference_equity():
    sizing = PositionSizing(method=SizingMethod.fixed_fraction, fraction=0.1)
    qty = compute_quantity(
        sizing, price=Decimal("100"), meta=_meta(),
        reference_equity_usd=Decimal("2000"),
    )
    # 0.1 * 2000 = 200; 200 / 100 = 2.0
    assert qty == Decimal("2")


def test_signal_proportional_scales_by_confidence():
    sizing = PositionSizing(method=SizingMethod.signal_proportional, fraction=0.02)
    full = compute_quantity(
        sizing, price=Decimal("100"), meta=_meta(), confidence=Decimal(1)
    )
    half = compute_quantity(
        sizing, price=Decimal("100"), meta=_meta(), confidence=Decimal("0.5")
    )
    assert full == Decimal("0.2")
    assert half == Decimal("0.1")  # scaled by confidence 0.5


def test_signal_proportional_confidence_clamped():
    sizing = PositionSizing(method=SizingMethod.signal_proportional, fraction=0.02)
    over = compute_quantity(
        sizing, price=Decimal("100"), meta=_meta(), confidence=Decimal("5")
    )
    under = compute_quantity(
        sizing, price=Decimal("100"), meta=_meta(), confidence=Decimal("-5")
    )
    # confidence clamped to [0, 1]: 5 -> 1, -5 -> 0 (lifted to min base).
    assert over == Decimal("0.2")
    assert under == Decimal("0.001")  # zero notional lifted to venue minimum


def test_min_base_amount_lift():
    # Tiny notional at a high price falls below min_base and is lifted.
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=0.01)
    qty = compute_quantity(sizing, price=Decimal("1000"), meta=_meta())
    assert qty >= Decimal("0.001")  # lifted to min_base_amount
    assert qty == Decimal("0.001")


def test_quantized_to_size_decimals():
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=50.0)
    qty = compute_quantity(
        sizing, price=Decimal("100"), meta=_meta(size_decimals=0, min_base="1")
    )
    # 0 decimals -> integer step; 0.5 quantizes down to 0, lifted to min_base 1.
    assert qty == Decimal("1")
    assert qty.as_tuple().exponent == 0


def test_price_zero_raises():
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=50.0)
    with pytest.raises(ValueError):
        compute_quantity(sizing, price=Decimal("0"), meta=_meta())


def test_negative_price_raises():
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=50.0)
    with pytest.raises(ValueError):
        compute_quantity(sizing, price=Decimal("-1"), meta=_meta())


def test_float_price_raises():
    sizing = PositionSizing(method=SizingMethod.fixed_notional, notional_usd=50.0)
    with pytest.raises(ValueError):
        compute_quantity(sizing, price=100.0, meta=_meta())  # type: ignore[arg-type]


def test_result_is_decimal_never_float():
    sizing = PositionSizing(method=SizingMethod.fixed_fraction, fraction=0.02)
    qty = compute_quantity(sizing, price=Decimal("100"), meta=_meta())
    assert isinstance(qty, Decimal)
    assert not isinstance(qty, float)
