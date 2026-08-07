"""Pre-trade market-impact estimation for the risk engine.

This module once held the V1 *simulated fill* model, since removed. The
fill-synthesis functions (``price_market_order``, ``price_limit_order``,
``PriceQuote`` and their helpers) were removed with forward paper/shadow
execution in Plan 1 of the live-trading program: fills now only ever come from
the venue.

What remains is pre-trade *estimation* used by risk validation before an order
is authorized:

- :class:`BookQuote` -- the top-of-book snapshot the risk engine evaluates
  against (and snapshots into the persisted decision);
- :func:`synthesize_book` -- builds a two-sided quote from market snapshots
  when the venue book is one-sided or absent (Plan 2 replaces the input with
  authoritative venue book data);
- :func:`slippage_bps` / :func:`window_liquidity` -- conservative impact
  estimates used to reject orders whose modeled cost exceeds mandate limits.

Every function is a pure, deterministic function of its arguments: no
randomness, no wall-clock reads, exact ``Decimal`` arithmetic throughout.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..money import add, bps, div, dsqrt, mul, q, sub


# --- model constants ------------------------------------------------------
# Deliberately module-level and explicit rather than configuration, so risk
# estimates cannot be quietly loosened by editing a settings row.

SYNTHETIC_SPREAD_BPS = Decimal("8")
"""Full spread assumed when top-of-book is unavailable but mark is fresh."""

PARTICIPATION_RATE = Decimal("0.0005")
"""Fraction of rolling 24h volume assumed available in one fill window."""

BASE_IMPACT_BPS = Decimal("1")
LINEAR_IMPACT_BPS = Decimal("40")
SQRT_IMPACT_BPS = Decimal("25")
MAX_MODEL_SLIPPAGE_BPS = Decimal("500")


@dataclass(frozen=True)
class BookQuote:
    """Top of book for one market at one instant."""

    bid: Decimal
    ask: Decimal
    mark: Decimal
    recent_volume: Decimal
    synthetic: bool


def synthesize_book(
    mark: Decimal,
    bid: Decimal | None,
    ask: Decimal | None,
    recent_volume: Decimal,
) -> BookQuote:
    """Return a usable two-sided book, synthesizing one if the venue lacks it.

    A one-sided book is treated as absent: evaluating a sell against a real
    bid while evaluating a buy against a synthetic ask would make the two
    directions inconsistent with each other.
    """
    mark = q(mark)
    if mark <= 0:
        raise ValueError("mark price must be positive")
    volume = q(recent_volume) if recent_volume is not None else q(0)
    if volume < 0:
        raise ValueError("recent volume cannot be negative")

    if bid is not None and ask is not None:
        bid_value, ask_value = q(bid), q(ask)
        if bid_value > 0 and ask_value > 0 and ask_value >= bid_value:
            return BookQuote(
                bid=bid_value, ask=ask_value, mark=mark,
                recent_volume=volume, synthetic=False,
            )

    half_spread = bps(mark, div(SYNTHETIC_SPREAD_BPS, Decimal(2)))
    return BookQuote(
        bid=q(sub(mark, half_spread)), ask=q(add(mark, half_spread)), mark=mark,
        recent_volume=volume, synthetic=True,
    )


def window_liquidity(recent_volume: Decimal) -> Decimal:
    """Notional the model assumes can be absorbed in one fill window."""
    return q(mul(q(recent_volume), PARTICIPATION_RATE))


def slippage_bps(order_notional: Decimal, recent_volume: Decimal) -> Decimal:
    """Linear-plus-square-root price impact, in basis points, capped.

    A market with no reported volume is treated as fully illiquid rather than
    as free to trade -- dividing by zero volume must not read as zero impact.
    """
    notional = q(order_notional).copy_abs()
    liquidity = window_liquidity(recent_volume)
    if liquidity <= 0:
        return MAX_MODEL_SLIPPAGE_BPS

    participation = q(div(notional, liquidity))
    impact = add(
        add(BASE_IMPACT_BPS, q(mul(LINEAR_IMPACT_BPS, participation))),
        q(mul(SQRT_IMPACT_BPS, dsqrt(participation))),
    )
    return q(min(impact, MAX_MODEL_SLIPPAGE_BPS))
