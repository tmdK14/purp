"""Deterministic bounded emergency-exit planning (Plan 3 Task 6 / §13)."""
from decimal import Decimal

import pytest

from purp_trading_core.emergency import (
    EmergencyExitInput,
    plan_emergency_exit,
    widened_slippage_bps,
)


class _Meta:
    size_decimals = 4
    price_decimals = 2
    min_base_amount = Decimal("0.0001")
    min_quote_amount = Decimal("1")


def _inp(**over) -> EmergencyExitInput:
    base = dict(
        remaining_position=Decimal("0.5"),  # long -> exit sells
        normal_slippage_bps=Decimal("30"),
        max_emergency_slippage_bps=Decimal("150"),
        attempt_number=0,
        reference_price=Decimal("2000.00"),
        market_meta=_Meta(),
        prior_partial_fill=False,
        book_is_fresh=True,
    )
    base.update(over)
    return EmergencyExitInput(**base)


def test_widening_is_deterministic_and_monotonic():
    a = widened_slippage_bps(normal=Decimal("30"), maximum=Decimal("150"), attempt=0)
    b = widened_slippage_bps(normal=Decimal("30"), maximum=Decimal("150"), attempt=3)
    c = widened_slippage_bps(normal=Decimal("30"), maximum=Decimal("150"), attempt=3)
    assert a == Decimal("30")  # first attempt at the normal limit
    assert b > a
    assert b == c  # deterministic


def test_widening_never_exceeds_maximum():
    for attempt in range(0, 100):
        s = widened_slippage_bps(normal=Decimal("30"), maximum=Decimal("150"), attempt=attempt)
        assert s <= Decimal("150")
    assert widened_slippage_bps(normal=Decimal("30"), maximum=Decimal("150"), attempt=999) == Decimal("150")


def test_every_exit_is_reduce_only_and_never_reverses():
    plan = plan_emergency_exit(_inp())
    assert plan is not None
    assert plan.reduce_only is True
    assert plan.is_ask is True  # selling to reduce a long
    assert plan.quantity <= Decimal("0.5")  # never exceeds the position (no reversal)


def test_short_position_exit_buys():
    plan = plan_emergency_exit(_inp(remaining_position=Decimal("-0.5")))
    assert plan is not None
    assert plan.is_ask is False  # buying to reduce a short
    assert plan.reduce_only is True


def test_sell_exit_price_is_protectively_rounded_and_below_reference():
    plan = plan_emergency_exit(_inp(attempt_number=2))
    # A sell's worst acceptable price is below the reference by the slippage.
    assert plan.limit_price < Decimal("2000.00")
    # Rounded to the price tick.
    assert plan.limit_price == plan.limit_price.quantize(Decimal("0.01"))


def test_slippage_never_exceeds_ceiling_in_plan():
    plan = plan_emergency_exit(_inp(attempt_number=999))
    assert plan.slippage_bps <= Decimal("150")


def test_stale_book_yields_no_plan():
    assert plan_emergency_exit(_inp(book_is_fresh=False)) is None


def test_flat_position_yields_no_plan():
    assert plan_emergency_exit(_inp(remaining_position=Decimal("0"))) is None


def test_float_input_rejected():
    with pytest.raises(TypeError):
        _inp(remaining_position=0.5)
