"""Precision-safe quantization and tick conversion for the Lighter adapter."""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.venues.lighter.precision import (
    BelowVenueMinimum,
    ExceedsApprovedLimit,
    check_within_caps,
    enforce_minimums,
    price_to_ticks,
    quantize_buy_limit,
    quantize_sell_limit,
    quantize_size_down,
    size_to_ticks,
    ticks_to_price,
    ticks_to_size,
)
from app.venues.lighter.types import MarketMeta


def _btc() -> MarketMeta:
    # size_decimals 5 (tick 0.00001), price_decimals 1 (tick 0.1).
    return MarketMeta(
        market_id=1,
        symbol="BTC",
        status="active",
        size_decimals=5,
        price_decimals=1,
        min_base_amount=Decimal("0.00020"),
        min_quote_amount=Decimal("10.000000"),
        taker_fee=Decimal("0"),
        maker_fee=Decimal("0"),
    )


def _eth() -> MarketMeta:
    # size_decimals 4 (tick 0.0001), price_decimals 2 (tick 0.01).
    return MarketMeta(
        market_id=0,
        symbol="ETH",
        status="active",
        size_decimals=4,
        price_decimals=2,
        min_base_amount=Decimal("0.0050"),
        min_quote_amount=Decimal("10.000000"),
        taker_fee=Decimal("0"),
        maker_fee=Decimal("0"),
    )


def test_buy_limit_rounds_down_to_tick():
    # Ceiling must never rise: 60000.47 -> 60000.4 (tick 0.1).
    assert quantize_buy_limit(Decimal("60000.47"), _btc()) == Decimal("60000.4")


def test_sell_limit_rounds_up_to_tick():
    # Floor must never fall: 60000.42 -> 60000.5 (tick 0.1).
    assert quantize_sell_limit(Decimal("60000.42"), _btc()) == Decimal("60000.5")


def test_buy_limit_already_on_tick_unchanged():
    assert quantize_buy_limit(Decimal("60000.4"), _btc()) == Decimal("60000.4")


def test_sell_limit_already_on_tick_unchanged():
    assert quantize_sell_limit(Decimal("60000.5"), _btc()) == Decimal("60000.5")


def test_size_rounds_down():
    # size_decimals 5: 1.000009 floors to 1.00000.
    assert quantize_size_down(Decimal("1.000009"), _btc()) == Decimal("1.00000")


def test_size_round_down_preserves_scale():
    result = quantize_size_down(Decimal("0.123456789"), _btc())
    assert result == Decimal("0.12345")


@pytest.mark.parametrize(
    "call",
    [
        lambda: quantize_size_down(1.0, _btc()),
        lambda: quantize_buy_limit(1.0, _btc()),
        lambda: quantize_sell_limit(1.0, _btc()),
        lambda: size_to_ticks(1.0, _btc()),
        lambda: price_to_ticks(1.0, _btc()),
        lambda: ticks_to_size(1.0, _btc()),
        lambda: ticks_to_price(1.0, _btc()),
        lambda: enforce_minimums(1.0, Decimal("1"), _btc()),
        lambda: enforce_minimums(Decimal("1"), 1.0, _btc()),
        lambda: check_within_caps(
            1.0, Decimal("1"), max_quantity=Decimal("1"), max_notional=Decimal("1")
        ),
        lambda: check_within_caps(
            Decimal("1"), 1.0, max_quantity=Decimal("1"), max_notional=Decimal("1")
        ),
        lambda: check_within_caps(
            Decimal("1"), Decimal("1"), max_quantity=1.0, max_notional=Decimal("1")
        ),
        lambda: check_within_caps(
            Decimal("1"), Decimal("1"), max_quantity=Decimal("1"), max_notional=1.0
        ),
    ],
)
def test_float_input_raises_type_error(call):
    with pytest.raises(TypeError):
        call()


def test_size_to_ticks_exact():
    assert size_to_ticks(Decimal("1.00000"), _btc()) == 100000
    assert size_to_ticks(Decimal("0.00020"), _btc()) == 20


def test_price_to_ticks_exact():
    assert price_to_ticks(Decimal("60000.4"), _btc()) == 600004


def test_size_to_ticks_residue_raises():
    # 1.000009 is finer than the 0.00001 size tick -> would lose precision.
    with pytest.raises(ValueError):
        size_to_ticks(Decimal("1.000009"), _btc())


def test_price_to_ticks_residue_raises():
    with pytest.raises(ValueError):
        price_to_ticks(Decimal("60000.47"), _btc())


def test_ticks_round_trip_size():
    meta = _btc()
    size = quantize_size_down(Decimal("2.34567"), meta)
    assert ticks_to_size(size_to_ticks(size, meta), meta) == size


def test_ticks_round_trip_price():
    meta = _btc()
    price = quantize_buy_limit(Decimal("60000.47"), meta)
    assert ticks_to_price(price_to_ticks(price, meta), meta) == price


def test_enforce_minimums_below_min_base_raises():
    with pytest.raises(BelowVenueMinimum):
        enforce_minimums(Decimal("0.00010"), Decimal("60000"), _btc())


def test_enforce_minimums_below_min_quote_raises():
    # size 0.00020 meets min_base but 0.00020 * 40000 = 8 < min_quote 10.
    with pytest.raises(BelowVenueMinimum):
        enforce_minimums(Decimal("0.00020"), Decimal("40000"), _btc())


def test_enforce_minimums_quote_floor_is_binding_above_base_floor():
    # size >= min_base yet notional < min_quote: the higher (quote) floor binds.
    meta = _btc()
    size = Decimal("0.00025")  # >= min_base 0.00020
    price = Decimal("30000")   # notional 7.5 < min_quote 10
    assert size >= meta.min_base_amount
    with pytest.raises(BelowVenueMinimum):
        enforce_minimums(size, price, meta)


def test_enforce_minimums_passes_when_both_floors_met():
    enforce_minimums(Decimal("0.00020"), Decimal("60000"), _btc())  # notional 12


def test_check_within_caps_size_over_max_quantity_raises():
    with pytest.raises(ExceedsApprovedLimit):
        check_within_caps(
            Decimal("1.00001"),
            Decimal("60000"),
            max_quantity=Decimal("1.00000"),
            max_notional=Decimal("1000000000"),
        )


def test_check_within_caps_notional_over_max_notional_raises():
    with pytest.raises(ExceedsApprovedLimit):
        check_within_caps(
            Decimal("1"),
            Decimal("60000"),
            max_quantity=Decimal("10"),
            max_notional=Decimal("59999.99"),
        )


def test_check_within_caps_exactly_at_cap_passes():
    check_within_caps(
        Decimal("1.00000"),
        Decimal("60000"),
        max_quantity=Decimal("1.00000"),
        max_notional=Decimal("60000"),
    )


def test_precision_metadata_change_no_silent_coercion():
    # Same Decimal, different market precision -> different ticks, deterministic,
    # no exception and no silent rounding of a value that fits both grids.
    size = Decimal("0.0100")
    btc, eth = _btc(), _eth()
    assert size_to_ticks(size, btc) == 1000   # 0.0100 * 10^5
    assert size_to_ticks(size, eth) == 100     # 0.0100 * 10^4
    assert size_to_ticks(size, btc) != size_to_ticks(size, eth)
