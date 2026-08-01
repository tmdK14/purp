"""Mandate validation and effective-limit calculation (Plan 3 Task 1)."""
from decimal import Decimal

import pytest

from purp_trading_core.mandate import (
    MandateSpec,
    MandateValidationError,
    effective,
    effective_after_increase,
    validate_mandate,
)


def _spec(**over) -> MandateSpec:
    base = dict(
        permitted_markets=("ETH", "BTC"),
        max_leverage=Decimal("10"),
        max_position_notional_per_market=Decimal("50000"),
        max_total_deployed_margin=Decimal("100000"),
        max_single_order_notional=Decimal("10000"),
        max_open_positions=5,
        daily_loss_halt=Decimal("1000"),
        max_drawdown=Decimal("2000"),
        normal_slippage_bps=Decimal("30"),
        max_emergency_slippage_bps=Decimal("150"),
        recovery_mode="manual",
    )
    base.update(over)
    return MandateSpec(**base)


# --- effective-limit calculation ------------------------------------------

def test_effective_limit_is_lowest_layer():
    assert effective(
        approved="10000", authorized="6000", platform="8000", venue="9000"
    ) == Decimal("6000")


def test_effective_limit_platform_can_bind():
    assert effective(
        approved="10000", authorized="10000", platform="7000", venue="9000"
    ) == Decimal("7000")


def test_effective_limit_venue_can_bind():
    assert effective(
        approved="10000", authorized="10000", platform="10000", venue="5000"
    ) == Decimal("5000")


def test_increase_needs_second_authorization():
    # A higher approved ceiling is inert until additional risk is deployed.
    assert effective_after_increase(
        previous="1000", approved="2000", deployed=False
    ) == Decimal("1000")


def test_increase_takes_effect_once_deployed():
    assert effective_after_increase(
        previous="1000", approved="2000", deployed=True
    ) == Decimal("2000")


def test_reduction_applies_immediately_even_without_new_authorization():
    # A REDUCED approved ceiling binds at once; the effective limit never
    # exceeds the current approved ceiling.
    assert effective_after_increase(
        previous="2000", approved="1500", deployed=False
    ) == Decimal("1500")


def test_effective_rejects_negative():
    with pytest.raises(ValueError):
        effective(approved="-1", authorized="1", platform="1", venue="1")


# --- mandate validation ----------------------------------------------------

def test_valid_mandate_passes():
    validate_mandate(_spec())


def test_rejects_empty_markets():
    with pytest.raises(MandateValidationError):
        validate_mandate(_spec(permitted_markets=()))


def test_rejects_leverage_below_one():
    with pytest.raises(MandateValidationError):
        validate_mandate(_spec(max_leverage=Decimal("0.5")))


def test_rejects_negative_values():
    for field in (
        "max_position_notional_per_market", "max_total_deployed_margin",
        "max_single_order_notional", "daily_loss_halt", "max_drawdown",
    ):
        with pytest.raises(MandateValidationError):
            validate_mandate(_spec(**{field: Decimal("-1")}))


def test_rejects_emergency_slippage_below_normal():
    with pytest.raises(MandateValidationError):
        validate_mandate(_spec(normal_slippage_bps=Decimal("50"),
                               max_emergency_slippage_bps=Decimal("40")))


def test_rejects_float_input():
    with pytest.raises(TypeError):
        _spec(max_leverage=10.0)


def test_rejects_bad_recovery_mode():
    with pytest.raises(MandateValidationError):
        validate_mandate(_spec(recovery_mode="auto"))


def test_rejects_nonpositive_open_positions():
    with pytest.raises(MandateValidationError):
        validate_mandate(_spec(max_open_positions=0))
