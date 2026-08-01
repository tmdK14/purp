"""Tests for the shared order-risk evaluator (Plan 3 Task 2).

Pure and fast: no DB, no clock, no I/O. A passing baseline is defined once; each
test drives exactly one rejection code by minimally perturbing that baseline, so
a change in check ordering or a missed guard shows up as a single failing test.
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from purp_trading_core.codes import RejectionCode
from purp_trading_core.evaluator import RiskInput, evaluate_order
from purp_trading_core.mandate import MandateSpec

D = Decimal


def _mandate(**overrides) -> MandateSpec:
    base = dict(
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
    base.update(overrides)
    return MandateSpec(**base)


def _baseline(**overrides) -> RiskInput:
    """A fully-passing risk-increasing buy that opens a fresh ETH position."""
    base = dict(
        market="ETH",
        side="buy",
        order_type="marketable_limit",
        reduce_only=False,
        quantity=D("1"),
        limit_price=D("2000"),
        slippage_bps=D("5"),
        expected_pre_position=D("0"),
        max_post_position=D("10"),
        execution_mode="normal",
        mandate=_mandate(),
        effective_leverage=D("5"),
        effective_position_notional=D("100000"),
        effective_order_notional=D("20000"),
        effective_total_margin=D("50000"),
        current_market_position=D("0"),
        open_positions_count=0,
        deployed_margin=D("0"),
        nav=D("10000"),
        day_start_nav=D("10000"),
        peak_nav=D("10000"),
        halted=False,
        revoked=False,
        reconciliation_fresh=True,
        unknown_orders_present=False,
        market_is_stale=False,
        eligibility_ok=True,
        notification_ready=True,
        is_risk_increasing=True,
    )
    base.update(overrides)
    return RiskInput(**base)


def test_baseline_allowed():
    assert evaluate_order(_baseline()) is None


def test_revoked():
    assert evaluate_order(_baseline(revoked=True)) is RejectionCode.AGENT_REVOKED


def test_halted():
    assert evaluate_order(_baseline(halted=True)) is RejectionCode.AGENT_HALTED


def test_revoked_precedes_halted():
    inp = _baseline(revoked=True, halted=True)
    assert evaluate_order(inp) is RejectionCode.AGENT_REVOKED


def test_unknown_order_blocks_increasing():
    inp = _baseline(unknown_orders_present=True)
    assert evaluate_order(inp) is RejectionCode.UNKNOWN_ORDER_OUTSTANDING


def test_unknown_order_allows_reduce_only_exit():
    # A reduce-only exit must proceed even with an outstanding UNKNOWN order.
    inp = _baseline(
        unknown_orders_present=True,
        reduce_only=True,
        side="sell",
        expected_pre_position=D("5"),
        quantity=D("2"),
        is_risk_increasing=False,
    )
    assert evaluate_order(inp) is None


def test_reconciliation_stale_blocks_increasing():
    inp = _baseline(reconciliation_fresh=False)
    assert evaluate_order(inp) is RejectionCode.RECONCILIATION_STALE


def test_reconciliation_stale_allows_reduce_only_exit():
    inp = _baseline(
        reconciliation_fresh=False,
        reduce_only=True,
        side="sell",
        expected_pre_position=D("5"),
        quantity=D("2"),
        is_risk_increasing=False,
    )
    assert evaluate_order(inp) is None


def test_market_stale_is_not_enforced():
    # Documented decision: stale market data is a halt-trigger concern, not a
    # per-order rejection, because codes.py has no clean STALE_MARKET code.
    assert evaluate_order(_baseline(market_is_stale=True)) is None


def test_unsupported_order_type():
    inp = _baseline(order_type="market")
    assert evaluate_order(inp) is RejectionCode.UNSUPPORTED_ORDER_TYPE


def test_invalid_price():
    inp = _baseline(limit_price=D("0"))
    assert evaluate_order(inp) is RejectionCode.INVALID_PRICE


def test_market_not_allowed():
    inp = _baseline(market="BTC")
    assert evaluate_order(inp) is RejectionCode.MARKET_NOT_ALLOWED


def test_eligibility_failed():
    inp = _baseline(eligibility_ok=False)
    assert evaluate_order(inp) is RejectionCode.ELIGIBILITY_FAILED


def test_eligibility_skipped_for_reduce_only_exit():
    inp = _baseline(
        eligibility_ok=False,
        reduce_only=True,
        side="sell",
        expected_pre_position=D("5"),
        quantity=D("2"),
        is_risk_increasing=False,
    )
    assert evaluate_order(inp) is None


def test_notification_not_ready():
    inp = _baseline(notification_ready=False)
    assert evaluate_order(inp) is RejectionCode.NOTIFICATION_NOT_READY


def test_reduce_only_reversal_sell_no_long():
    inp = _baseline(
        reduce_only=True, side="sell", expected_pre_position=D("0"),
        quantity=D("1"), is_risk_increasing=False,
    )
    assert evaluate_order(inp) is RejectionCode.REDUCE_ONLY_REVERSAL


def test_reduce_only_reversal_sell_overshoots():
    inp = _baseline(
        reduce_only=True, side="sell", expected_pre_position=D("2"),
        quantity=D("3"), is_risk_increasing=False,
    )
    assert evaluate_order(inp) is RejectionCode.REDUCE_ONLY_REVERSAL


def test_reduce_only_sell_ok():
    inp = _baseline(
        reduce_only=True, side="sell", expected_pre_position=D("5"),
        quantity=D("5"), is_risk_increasing=False,
    )
    assert evaluate_order(inp) is None


def test_reduce_only_reversal_buy_no_short():
    inp = _baseline(
        reduce_only=True, side="buy", expected_pre_position=D("0"),
        quantity=D("1"), is_risk_increasing=False,
    )
    assert evaluate_order(inp) is RejectionCode.REDUCE_ONLY_REVERSAL


def test_reduce_only_reversal_buy_overshoots():
    inp = _baseline(
        reduce_only=True, side="buy", expected_pre_position=D("-2"),
        quantity=D("3"), is_risk_increasing=False,
    )
    assert evaluate_order(inp) is RejectionCode.REDUCE_ONLY_REVERSAL


def test_reduce_only_buy_ok():
    inp = _baseline(
        reduce_only=True, side="buy", expected_pre_position=D("-4"),
        quantity=D("4"), is_risk_increasing=False,
    )
    assert evaluate_order(inp) is None


def test_non_reduce_only_exit():
    # Not reduce_only but flagged as shedding risk -> incoherent.
    inp = _baseline(reduce_only=False, is_risk_increasing=False)
    assert evaluate_order(inp) is RejectionCode.NON_REDUCE_ONLY_EXIT


def test_slippage_too_high_normal():
    inp = _baseline(slippage_bps=D("11"))
    assert evaluate_order(inp) is RejectionCode.SLIPPAGE_TOO_HIGH


def test_slippage_ok_at_normal_ceiling():
    inp = _baseline(slippage_bps=D("10"))
    assert evaluate_order(inp) is None


def test_emergency_slippage_ceiling():
    # 30 bps exceeds the 10 bps normal ceiling but is within the 50 bps
    # emergency ceiling.
    normal = _baseline(execution_mode="normal", slippage_bps=D("30"))
    assert evaluate_order(normal) is RejectionCode.SLIPPAGE_TOO_HIGH
    emergency = _baseline(execution_mode="emergency", slippage_bps=D("30"))
    assert evaluate_order(emergency) is None


def test_emergency_slippage_never_exceeds_max():
    inp = _baseline(execution_mode="emergency", slippage_bps=D("51"))
    assert evaluate_order(inp) is RejectionCode.SLIPPAGE_TOO_HIGH


def test_max_order_notional_exceeded():
    # 11 * 2000 = 22000 > effective_order_notional 20000; keep it under the
    # position cap so this fires first.
    inp = _baseline(
        quantity=D("11"), max_post_position=D("20"),
        effective_position_notional=D("0"),
    )
    assert evaluate_order(inp) is RejectionCode.MAX_ORDER_NOTIONAL_EXCEEDED


def test_max_order_notional_unconfigured_skips():
    inp = _baseline(
        quantity=D("11"), max_post_position=D("20"),
        effective_order_notional=D("0"), effective_position_notional=D("0"),
        effective_total_margin=D("0"), effective_leverage=D("0"),
    )
    assert evaluate_order(inp) is None


def test_max_position_exceeded_by_magnitude():
    # post magnitude 6 > max_post_position 5.
    inp = _baseline(quantity=D("6"), max_post_position=D("5"))
    assert evaluate_order(inp) is RejectionCode.MAX_POSITION_EXCEEDED


def test_max_position_exceeded_by_notional():
    # magnitude within max_post_position, but notional 2*2000=4000 > cap 3000.
    inp = _baseline(
        quantity=D("2"), max_post_position=D("10"),
        effective_position_notional=D("3000"),
    )
    assert evaluate_order(inp) is RejectionCode.MAX_POSITION_EXCEEDED


def test_max_leverage_exceeded():
    # deployed 40000 + order 2000 = 42000; / nav 10000 = 4.2 > cap 4.
    inp = _baseline(deployed_margin=D("40000"), effective_leverage=D("4"),
                    effective_total_margin=D("0"))
    assert evaluate_order(inp) is RejectionCode.MAX_LEVERAGE_EXCEEDED


def test_max_total_margin_exceeded():
    # deployed 49000 + order 2000 = 51000 > effective_total_margin 50000; keep
    # leverage headroom so margin fires.
    inp = _baseline(deployed_margin=D("49000"), effective_leverage=D("0"),
                    effective_total_margin=D("50000"))
    assert evaluate_order(inp) is RejectionCode.MAX_TOTAL_MARGIN_EXCEEDED


def test_max_open_positions_exceeded():
    inp = _baseline(current_market_position=D("0"), open_positions_count=3,
                    mandate=_mandate(max_open_positions=3))
    assert evaluate_order(inp) is RejectionCode.MAX_OPEN_POSITIONS_EXCEEDED


def test_open_positions_not_counted_for_existing_market():
    # Adding to an existing position does not consume a new open-position slot.
    inp = _baseline(current_market_position=D("2"), open_positions_count=3,
                    mandate=_mandate(max_open_positions=3))
    assert evaluate_order(inp) is None


def test_daily_loss_halt():
    inp = _baseline(day_start_nav=D("10000"), nav=D("8900"),
                    mandate=_mandate(daily_loss_halt=D("1000")))
    assert evaluate_order(inp) is RejectionCode.DAILY_LOSS_HALT


def test_drawdown_halt():
    inp = _baseline(peak_nav=D("12000"), nav=D("9900"),
                    mandate=_mandate(max_drawdown=D("2000")))
    assert evaluate_order(inp) is RejectionCode.DRAWDOWN_HALT


def test_daily_loss_and_drawdown_skipped_for_reduce_only_exit():
    inp = _baseline(
        reduce_only=True, side="sell", expected_pre_position=D("5"),
        quantity=D("2"), is_risk_increasing=False,
        day_start_nav=D("10000"), nav=D("1"), peak_nav=D("20000"),
    )
    assert evaluate_order(inp) is None


@pytest.mark.parametrize(
    "field",
    [
        "quantity", "limit_price", "slippage_bps", "expected_pre_position",
        "max_post_position", "effective_leverage", "effective_position_notional",
        "effective_order_notional", "effective_total_margin",
        "current_market_position", "deployed_margin", "nav", "day_start_nav",
        "peak_nav",
    ],
)
def test_float_rejected(field):
    with pytest.raises(TypeError):
        _baseline(**{field: 1.0})


def test_bool_rejected_in_decimal_slot():
    with pytest.raises(TypeError):
        _baseline(quantity=True)


def test_bad_side_rejected():
    with pytest.raises(ValueError):
        _baseline(side="long")


def test_bad_execution_mode_rejected():
    with pytest.raises(ValueError):
        _baseline(execution_mode="turbo")


def test_replace_keeps_evaluator_pure():
    # ``replace`` produces an independent frozen instance; the original verdict
    # is unchanged.
    inp = _baseline()
    worse = replace(inp, revoked=True)
    assert evaluate_order(inp) is None
    assert evaluate_order(worse) is RejectionCode.AGENT_REVOKED
