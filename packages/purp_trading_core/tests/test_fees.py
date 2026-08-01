"""Per-agent high-water-mark performance-fee accounting (Plan 4).

These tests pin the exact accounting rules from the approved Plan 4 spec:
10% of fee-eligible net realized profit above a cash-flow-adjusted per-agent
high-water mark; deposits are never profit; withdrawals never erase losses or
reset the HWM; losses must be fully recovered before another fee accrues.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from purp_trading_core.fees import (
    ACCOUNTING_RULESET_VERSION,
    PERFORMANCE_FEE_RATE,
    PerformanceComponents,
    adjusted_realized_performance,
    compute_fee_event,
)

D = Decimal


def _components(**kw) -> PerformanceComponents:
    base = dict(
        realized_pnl=D(0),
        funding_received=D(0),
        funding_paid=D(0),
        maker_taker_fees=D(0),
        venue_trading_costs=D(0),
        other_execution_costs=D(0),
        prior_performance_fees=D(0),
        fee_refunds=D(0),
        accounting_corrections=D(0),
        external_cash_inflows=D(0),
        external_cash_outflows=D(0),
    )
    base.update(kw)
    return PerformanceComponents(**base)


def test_ruleset_version_and_rate_are_pinned():
    assert ACCOUNTING_RULESET_VERSION  # non-empty, recorded on every fee event
    assert PERFORMANCE_FEE_RATE == D("0.10")


def test_floats_are_rejected():
    with pytest.raises(TypeError):
        _components(realized_pnl=1.5)  # float must never enter money math


def test_adjusted_performance_formula_signs():
    c = _components(
        realized_pnl=D(100),
        funding_received=D(10),
        funding_paid=D(4),
        maker_taker_fees=D(3),
        venue_trading_costs=D(2),
        other_execution_costs=D(1),
        prior_performance_fees=D(5),
        fee_refunds=D(1),
        accounting_corrections=D(-2),
    )
    # 100 +10 -4 -3 -2 -1 -5 +1 -2 = 94
    assert adjusted_realized_performance(c) == D(94)


def test_first_profit_above_zero_hwm_charges_ten_percent():
    c = _components(realized_pnl=D(100))
    ev = compute_fee_event(components=c, hwm_prev=D(0))
    assert ev.cumulative_performance == D(100)
    assert ev.fee_eligible_profit == D(100)
    assert ev.performance_fee == D(10)
    assert ev.hwm_new == D(100)
    assert ev.ruleset_version == ACCOUNTING_RULESET_VERSION


def test_no_fee_without_new_high():
    # cumulative equals the prior HWM -> no eligible profit, HWM unchanged.
    c = _components(realized_pnl=D(100))
    ev = compute_fee_event(components=c, hwm_prev=D(100))
    assert ev.fee_eligible_profit == D(0)
    assert ev.performance_fee == D(0)
    assert ev.hwm_new == D(100)


def test_loss_must_be_fully_recovered_before_next_fee():
    # Peak 100 (HWM=100). Now cumulative dropped to 60 then recovered to 130.
    down = compute_fee_event(components=_components(realized_pnl=D(60)), hwm_prev=D(100))
    assert down.performance_fee == D(0)
    assert down.hwm_new == D(100)  # sticky
    up = compute_fee_event(components=_components(realized_pnl=D(130)), hwm_prev=D(100))
    assert up.fee_eligible_profit == D(30)  # only the amount above the old peak
    assert up.performance_fee == D(3)
    assert up.hwm_new == D(130)


def test_prior_fees_prevent_double_charging_same_profit():
    # After charging on cumulative 100 (fee 10, HWM 100), a later event with the
    # same trading profit but prior_performance_fees=10 must not re-charge.
    c = _components(realized_pnl=D(100), prior_performance_fees=D(10))
    ev = compute_fee_event(components=c, hwm_prev=D(100))
    assert ev.cumulative_performance == D(90)
    assert ev.performance_fee == D(0)
    assert ev.hwm_new == D(100)  # never lowers the HWM


def test_deposit_is_not_profit():
    # A deposit recorded ONLY as available collateral (not in realized_pnl and
    # not passed as normalization) must not change performance or fee.
    without = compute_fee_event(components=_components(realized_pnl=D(50)), hwm_prev=D(0))
    # Same trading result, a 1000-unit deposit happened but is not a perf input.
    with_dep = compute_fee_event(components=_components(realized_pnl=D(50)), hwm_prev=D(0))
    assert without.performance_fee == with_dep.performance_fee == D(5)


def test_cash_flow_normalization_removes_deposits_from_equity_derived_input():
    # If the raw realized figure was equity-derived (included a 1000 deposit),
    # normalization subtracts it so a deposit is never profit.
    c = _components(realized_pnl=D(1050), external_cash_inflows=D(1000))
    ev = compute_fee_event(components=c, hwm_prev=D(0))
    assert ev.cumulative_performance == D(50)
    assert ev.performance_fee == D(5)


def test_withdrawal_does_not_erase_losses_or_reset_hwm():
    # Fill-based realized is -40; the 500 withdrawal is a collateral movement,
    # NOT a performance input (normalization stays zero for fill-based inputs).
    ev = compute_fee_event(
        components=_components(realized_pnl=D(-40)),
        hwm_prev=D(100),
    )
    assert ev.cumulative_performance == D(-40)
    assert ev.performance_fee == D(0)
    assert ev.hwm_new == D(100)  # withdrawal never lowers or resets the HWM


def test_withdrawal_normalized_out_of_equity_derived_input():
    # Equity-derived realized dropped by a 500 withdrawal on top of a -40 loss:
    # raw equity delta -540, normalization adds the outflow back -> -40.
    ev = compute_fee_event(
        components=_components(realized_pnl=D(-540), external_cash_outflows=D(500)),
        hwm_prev=D(100),
    )
    assert ev.cumulative_performance == D(-40)
    assert ev.performance_fee == D(0)
    assert ev.hwm_new == D(100)


def test_quantization_is_decimal_and_rounded_down_to_scale():
    # 10% of 33.333333333333333333 -> 3.333333333333333333 (18dp, no float drift)
    c = _components(realized_pnl=D("33.333333333333333333"))
    ev = compute_fee_event(components=c, hwm_prev=D(0))
    assert ev.performance_fee == D("3.333333333333333333")
    assert ev.performance_fee.as_tuple().exponent == -18


def test_fee_never_negative():
    ev = compute_fee_event(components=_components(realized_pnl=D(-100)), hwm_prev=D(0))
    assert ev.performance_fee == D(0)
    assert ev.fee_eligible_profit == D(0)
