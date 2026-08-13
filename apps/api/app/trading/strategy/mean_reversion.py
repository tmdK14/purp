"""Spike-fade mean reversion: the live strategy for agent 6.

The rule is deliberately simple, because a small sample cannot support a
complicated one:

    when the last completed hourly bar moved at least ``sigma_mult`` standard
    deviations, take the OPPOSITE side and hold for ``hold_hours``.

Sigma is the population standard deviation of hourly returns over a trailing
window, so the threshold adapts to the market's own volatility rather than a
hardcoded percentage.

WHY THIS SHAPE
--------------
Measured on 30 days of venue candles, trading *every* hour loses on every
market: hourly returns carry no exploitable autocorrelation, so each trade pays
the spread for nothing (51 of 52 configurations negative). Two changes flip it:

* only act on large moves, so the spread is paid rarely; and
* hold ~24h, so the spread is amortised over a full reversion cycle.

That structure is what survived out-of-sample: every ``hold=24`` configuration
stayed positive on unseen data while every ``hold=8`` one collapsed. The
coherence across markets is the evidence, not any single backtest number.

HONEST LIMITS
-------------
The out-of-sample window contains ~7 ETH trades. That is far too few for
statistical confidence: it is directionally encouraging, not proven. Live
trading is therefore also a forward test, and the sizing reflects that.

This module is PURE: no I/O, no clock, no venue access. It maps a price history
to a decision and nothing else.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Sequence

__all__ = [
    "MeanReversionConfig",
    "EntrySignal",
    "ExitSignal",
    "compute_sigma_bps",
    "evaluate_entry",
    "evaluate_exit",
]

Side = Literal["buy", "sell"]


@dataclass(frozen=True, slots=True)
class MeanReversionConfig:
    """Tuned on 30d of hourly candles; validated out-of-sample.

    ``sigma_mult`` 2.0 and ``hold_hours`` 24 were the best ETH configuration in
    the in-sample half and remained the best in the out-of-sample half. The
    other parameters are risk rails rather than fitted values.
    """

    sigma_mult: Decimal = Decimal("2.0")
    hold_hours: int = 24
    lookback_bars: int = 168  # 7 days of hourly bars for the sigma estimate
    min_bars: int = 48  # refuse to trade on a thin history
    #: Abandon the position early if it moves this far against us. Set wide
    #: relative to the signal so ordinary noise does not stop us out before the
    #: reversion has had its 24 hours.
    stop_loss_bps: Decimal = Decimal("400")
    #: Never act on a bar whose move is implausibly large: on a thin venue that
    #: is usually a bad print or a market event, not a fade opportunity.
    max_move_bps: Decimal = Decimal("1500")


@dataclass(frozen=True, slots=True)
class EntrySignal:
    side: Side
    move_bps: Decimal
    sigma_bps: Decimal
    threshold_bps: Decimal
    reason: str


@dataclass(frozen=True, slots=True)
class ExitSignal:
    should_exit: bool
    reason: str
    unrealised_bps: Decimal


def _returns_bps(closes: Sequence[Decimal]) -> list[Decimal]:
    out: list[Decimal] = []
    for i in range(1, len(closes)):
        prev = closes[i - 1]
        if prev <= 0:
            continue
        out.append((closes[i] - prev) / prev * Decimal(10000))
    return out


def compute_sigma_bps(closes: Sequence[Decimal], config: MeanReversionConfig) -> Decimal:
    """Population stdev of hourly returns (bps) over the trailing lookback."""
    rets = _returns_bps(closes)[-config.lookback_bars :]
    if len(rets) < 2:
        return Decimal(0)
    sigma = statistics.pstdev([float(r) for r in rets])
    return Decimal(str(sigma))


def evaluate_entry(
    closes: Sequence[Decimal], config: MeanReversionConfig
) -> EntrySignal | None:
    """Return an entry signal for the LAST completed bar, or ``None``.

    Fades the move: an up-bar produces ``sell``, a down-bar ``buy``.
    """
    if len(closes) < max(config.min_bars, 3):
        return None
    rets = _returns_bps(closes)
    if not rets:
        return None
    last = rets[-1]
    sigma = compute_sigma_bps(closes, config)
    if sigma <= 0:
        return None
    threshold = sigma * config.sigma_mult
    if abs(last) < threshold:
        return None
    if abs(last) > config.max_move_bps:
        # Implausible print / market event -- stand aside rather than fade it.
        return None
    side: Side = "sell" if last > 0 else "buy"
    return EntrySignal(
        side=side,
        move_bps=last,
        sigma_bps=sigma,
        threshold_bps=threshold,
        reason=(
            f"last bar {last:.1f}bps vs {config.sigma_mult}x sigma "
            f"({threshold:.1f}bps) -> fade {side}"
        ),
    )


def evaluate_exit(
    *,
    side: Side,
    entry_price: Decimal,
    current_price: Decimal,
    bars_held: int,
    config: MeanReversionConfig,
) -> ExitSignal:
    """Exit on the holding period elapsing, or on the stop being breached."""
    if entry_price <= 0:
        return ExitSignal(True, "invalid entry price", Decimal(0))
    direction = Decimal(1) if side == "buy" else Decimal(-1)
    unrealised = (current_price - entry_price) / entry_price * Decimal(10000) * direction
    if unrealised <= -config.stop_loss_bps:
        return ExitSignal(True, f"stop loss {unrealised:.1f}bps", unrealised)
    if bars_held >= config.hold_hours:
        return ExitSignal(True, f"hold period reached ({bars_held}h)", unrealised)
    return ExitSignal(False, f"holding ({bars_held}/{config.hold_hours}h)", unrealised)
