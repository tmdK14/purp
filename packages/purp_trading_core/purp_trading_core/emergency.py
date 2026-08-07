"""Deterministic bounded emergency-exit planning (Plan 3 Task 6 / §13).

Pure and deterministic so both the emergency controller (which acts) and the
signer (which re-enforces the ceiling) compute the same plan. Every exit is
reduce-only LIMIT+IOC, never a market order and never a reversal; the emergency
slippage widens in fixed deterministic steps from the normal limit toward the
user-approved absolute maximum and **never exceeds it**. A stale order book or
a flat position yields no plan (never trade on stale pricing).
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Protocol

# Number of widening steps from the normal limit to the emergency maximum.
_WIDENING_STEPS = 5


class _MetaLike(Protocol):
    price_decimals: int
    size_decimals: int


def _reject_float(name: str, value: object) -> None:
    if isinstance(value, float):
        raise TypeError(f"{name} must not be a float: {value!r}")


def widened_slippage_bps(*, normal: Decimal, maximum: Decimal, attempt: int) -> Decimal:
    """Deterministic emergency slippage for ``attempt`` (0-based).

    Attempt 0 uses the normal limit; each subsequent attempt widens by a fixed
    step of ``(maximum - normal) / _WIDENING_STEPS`` and is clamped so it never
    exceeds ``maximum``.
    """
    _reject_float("normal", normal)
    _reject_float("maximum", maximum)
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    if maximum < normal:
        raise ValueError("maximum must be >= normal")
    step = (maximum - normal) / Decimal(_WIDENING_STEPS)
    candidate = normal + step * Decimal(attempt)
    return candidate if candidate < maximum else maximum


@dataclass(frozen=True, slots=True)
class EmergencyExitInput:
    remaining_position: Decimal  # signed reconciled position (long > 0)
    normal_slippage_bps: Decimal
    max_emergency_slippage_bps: Decimal  # absolute user ceiling
    attempt_number: int
    reference_price: Decimal  # fresh mark/book reference
    market_meta: _MetaLike
    prior_partial_fill: bool
    book_is_fresh: bool

    def __post_init__(self) -> None:
        for name in (
            "remaining_position", "normal_slippage_bps",
            "max_emergency_slippage_bps", "reference_price",
        ):
            _reject_float(name, getattr(self, name))


@dataclass(frozen=True, slots=True)
class EmergencyExitPlan:
    reduce_only: bool
    is_ask: bool
    quantity: Decimal
    slippage_bps: Decimal
    limit_price: Decimal


def plan_emergency_exit(inp: EmergencyExitInput) -> EmergencyExitPlan | None:
    """Return the next bounded reduce-only exit plan, or None if none should be sent."""
    if not inp.book_is_fresh:
        return None  # never generate an order from stale pricing
    if inp.remaining_position == 0:
        return None  # already flat

    is_long = inp.remaining_position > 0
    is_ask = is_long  # sell to reduce a long; buy to reduce a short
    quantity = inp.remaining_position.copy_abs()  # never exceeds the position

    slippage = widened_slippage_bps(
        normal=inp.normal_slippage_bps,
        maximum=inp.max_emergency_slippage_bps,
        attempt=inp.attempt_number,
    )

    tick = Decimal(1).scaleb(-inp.market_meta.price_decimals)
    adjustment = inp.reference_price * slippage / Decimal(10000)
    if is_ask:
        # Selling: worst acceptable price is BELOW reference; round UP toward
        # reference so the executable floor never drops below intent.
        raw = inp.reference_price - adjustment
        limit_price = raw.quantize(tick, rounding=ROUND_UP)
    else:
        # Buying: worst acceptable price is ABOVE reference; round DOWN.
        raw = inp.reference_price + adjustment
        limit_price = raw.quantize(tick, rounding=ROUND_DOWN)

    return EmergencyExitPlan(
        reduce_only=True,
        is_ask=is_ask,
        quantity=quantity,
        slippage_bps=slippage,
        limit_price=limit_price,
    )
