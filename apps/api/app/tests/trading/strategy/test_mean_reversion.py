"""Spike-fade mean reversion signal tests (pure, no I/O)."""
from __future__ import annotations

from decimal import Decimal

from app.trading.strategy.mean_reversion import (
    MeanReversionConfig,
    compute_sigma_bps,
    evaluate_entry,
    evaluate_exit,
)

CFG = MeanReversionConfig()


def _series(n: int = 60, start: Decimal = Decimal("1000"), step_bps: Decimal = Decimal("10")):
    """A gently alternating series so sigma is small and predictable."""
    out = [start]
    for i in range(n):
        drift = step_bps if i % 2 == 0 else -step_bps
        out.append(out[-1] * (Decimal(1) + drift / Decimal(10000)))
    return out


def test_no_signal_on_quiet_market():
    assert evaluate_entry(_series(), CFG) is None


def test_refuses_to_trade_on_thin_history():
    assert evaluate_entry([Decimal("100"), Decimal("101")], CFG) is None


def test_up_spike_is_faded_short():
    s = _series()
    s.append(s[-1] * Decimal("1.02"))  # +200bps, far beyond 2 sigma
    sig = evaluate_entry(s, CFG)
    assert sig is not None and sig.side == "sell"
    assert sig.move_bps > sig.threshold_bps


def test_down_spike_is_faded_long():
    s = _series()
    s.append(s[-1] * Decimal("0.98"))
    sig = evaluate_entry(s, CFG)
    assert sig is not None and sig.side == "buy"
    assert abs(sig.move_bps) > sig.threshold_bps


def test_implausible_move_is_ignored_not_faded():
    """A 30% hourly bar on a thin venue is a bad print or an event, not an edge."""
    s = _series()
    s.append(s[-1] * Decimal("1.30"))
    assert evaluate_entry(s, CFG) is None


def test_threshold_scales_with_volatility():
    calm = _series(step_bps=Decimal("5"))
    wild = _series(step_bps=Decimal("50"))
    assert compute_sigma_bps(wild, CFG) > compute_sigma_bps(calm, CFG)
    # The same absolute move fires in the calm market but not the wild one.
    calm2 = list(calm) + [calm[-1] * Decimal("1.004")]
    wild2 = list(wild) + [wild[-1] * Decimal("1.004")]
    assert evaluate_entry(calm2, CFG) is not None
    assert evaluate_entry(wild2, CFG) is None


def test_exit_on_hold_period():
    e = evaluate_exit(side="sell", entry_price=Decimal("1000"),
                      current_price=Decimal("1000"), bars_held=24, config=CFG)
    assert e.should_exit and "hold period" in e.reason


def test_holds_before_period_elapses():
    e = evaluate_exit(side="sell", entry_price=Decimal("1000"),
                      current_price=Decimal("1000"), bars_held=5, config=CFG)
    assert not e.should_exit


def test_stop_loss_fires_for_short_when_price_rises():
    e = evaluate_exit(side="sell", entry_price=Decimal("1000"),
                      current_price=Decimal("1050"), bars_held=1, config=CFG)
    assert e.should_exit and "stop loss" in e.reason
    assert e.unrealised_bps < 0


def test_stop_loss_fires_for_long_when_price_falls():
    e = evaluate_exit(side="buy", entry_price=Decimal("1000"),
                      current_price=Decimal("950"), bars_held=1, config=CFG)
    assert e.should_exit and "stop loss" in e.reason


def test_profitable_move_does_not_trigger_stop():
    e = evaluate_exit(side="sell", entry_price=Decimal("1000"),
                      current_price=Decimal("950"), bars_held=1, config=CFG)
    assert not e.should_exit and e.unrealised_bps > 0


def test_everything_is_decimal_never_float():
    s = _series()
    s.append(s[-1] * Decimal("1.02"))
    sig = evaluate_entry(s, CFG)
    for v in (sig.move_bps, sig.sigma_bps, sig.threshold_bps):
        assert isinstance(v, Decimal)
