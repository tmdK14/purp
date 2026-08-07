"""Deterministic, non-submitting position sizing (Plan 7, Phase 3B).

Turns a strategy's :class:`PositionSizing` into an exact ``Decimal`` order
quantity for a market, using a *reference equity* basis. Because Phase 3A/3B are
non-submitting and no funded balance is assumed, the reference equity is an
explicit **sizing-preview basis**, not a real balance — it produces a validated,
venue-precise quantity for the prepared (never sent) order. All arithmetic is
``Decimal``; a ``float`` is never used.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN

from app.schemas.strategy_spec import PositionSizing, SizingMethod
from app.venues.lighter.types import MarketMeta

__all__ = ["compute_quantity", "DEFAULT_REFERENCE_EQUITY_USD"]

# A conservative default preview basis; overridable by the caller.
DEFAULT_REFERENCE_EQUITY_USD = Decimal("1000")


def _target_notional_usd(
    sizing: PositionSizing,
    *,
    reference_equity_usd: Decimal,
    confidence: Decimal,
) -> Decimal:
    """The intended position notional in USD (Decimal), by sizing method."""
    if sizing.method is SizingMethod.fixed_notional:
        # notional_usd is validated present for this method.
        return Decimal(str(sizing.notional_usd))
    fraction = Decimal(str(sizing.fraction))
    if sizing.method is SizingMethod.signal_proportional:
        # Scale the fraction by the signal confidence in [0, 1].
        fraction = fraction * max(Decimal(0), min(Decimal(1), confidence))
    # fixed_fraction, signal_proportional, and volatility_target (approximated
    # to fixed_fraction here — true vol-targeting needs a funded-equity vol
    # estimate that a non-submitting preview does not have) all map to a
    # fraction of the reference equity.
    return (reference_equity_usd * fraction).copy_abs()


def _quantize_down(value: Decimal, decimals: int) -> Decimal:
    step = Decimal(1).scaleb(-decimals) if decimals > 0 else Decimal(1)
    return value.quantize(step, rounding=ROUND_DOWN)


def compute_quantity(
    sizing: PositionSizing,
    *,
    price: Decimal,
    meta: MarketMeta,
    reference_equity_usd: Decimal = DEFAULT_REFERENCE_EQUITY_USD,
    confidence: Decimal = Decimal(1),
) -> Decimal:
    """Return a venue-precise base quantity (Decimal) for the intended notional.

    Quantizes DOWN to the market's size precision and lifts to the venue minimum
    base amount so the resulting prepared order is valid. ``price`` must be a
    positive Decimal (the reference/last price).
    """
    if not isinstance(price, Decimal) or price <= 0:
        raise ValueError("price must be a positive Decimal")
    notional = _target_notional_usd(
        sizing, reference_equity_usd=reference_equity_usd, confidence=confidence
    )
    raw_qty = notional / price
    qty = _quantize_down(raw_qty, meta.size_decimals)
    if qty < meta.min_base_amount:
        qty = _quantize_down(meta.min_base_amount, meta.size_decimals)
        if qty < meta.min_base_amount:
            # Rounding down fell below the floor; step up by one increment.
            step = Decimal(1).scaleb(-meta.size_decimals) if meta.size_decimals > 0 else Decimal(1)
            qty = qty + step
    return qty
