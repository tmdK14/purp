"""Precision-safe conversion between Decimal domain quantities and venue ticks.

The Lighter sequencer speaks integer *ticks*: ``base_amount = round(size *
10^size_decimals)`` and ``price = round(px * 10^price_decimals)`` (contract §3).
Purp holds every size and price as an exact ``Decimal`` and converts here, using
``Decimal.quantize`` only -- never a float, whose binary artifact would survive
into the signed order payload.

Rounding direction is a **Purp protective rule** (contract §3 defers the
direction to §8), not a venue rule. For a marketable IOC taker order the venue
treats ``price`` as the *worst acceptable price* (contract §4): the sequencer
cancels unless it can match at that price or better. Quantizing to a tick must
therefore never *loosen* that bound:

* A BUY's limit is the highest price it will accept. Rounding it UP would raise
  the executable ceiling and could let the order fill worse than the caller
  authorised, so a BUY limit is rounded DOWN, toward the reference price -- the
  ceiling can only tighten.
* A SELL's limit is the lowest price it will accept. Rounding it DOWN would drop
  the executable floor, so a SELL limit is rounded UP, toward the reference --
  the floor can only tighten.

Size is always floored (rounded DOWN): a quantized size can never exceed the
caller's requested size, which keeps the rounded result inside any approved
notional / quantity cap (see :func:`check_within_caps`).
"""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_UP, localcontext

from typing import Protocol


class MarketMetaLike(Protocol):
    """Structural market metadata the precision layer needs (MarketMeta satisfies it)."""

    size_decimals: int
    price_decimals: int
    min_base_amount: Decimal
    min_quote_amount: Decimal


class BelowVenueMinimum(ValueError):
    """Raised when an order is below the venue's base or quote minimum."""


class ExceedsApprovedLimit(ValueError):
    """Raised when a quantized order exceeds an approved quantity / notional cap."""


# Wide enough that scaling a 38-digit domain Decimal by up to 10^18 stays exact
# before the integrality check; the venue's decimals are single digits.
_SCALE_PRECISION = 80


def _reject_float(name: str, value: object) -> None:
    """A ``float`` can never enter a precision path; reject the type outright."""
    if isinstance(value, float):
        raise TypeError(f"{name} must not be a float: {value!r}")


def _require_decimal(name: str, value: object) -> Decimal:
    _reject_float(name, value)
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite")
    return value


def _size_step(meta: "MarketMetaLike") -> Decimal:
    """The size quantum: ``10^-size_decimals`` (e.g. ``0.00001`` for 5 decimals)."""
    return Decimal(1).scaleb(-meta.size_decimals)


def _price_step(meta: "MarketMetaLike") -> Decimal:
    """The price tick: ``10^-price_decimals`` (e.g. ``0.1`` for 1 decimal)."""
    return Decimal(1).scaleb(-meta.price_decimals)


def quantize_size_down(size: Decimal, meta: "MarketMetaLike") -> Decimal:
    """Floor ``size`` to the market's size step (``10^-size_decimals``).

    Flooring guarantees the quantized size never exceeds the requested size, so
    rounding alone can never push an order past an approved quantity cap.
    """
    size = _require_decimal("size", size)
    return size.quantize(_size_step(meta), rounding=ROUND_DOWN)


def quantize_buy_limit(price: Decimal, meta: "MarketMetaLike") -> Decimal:
    """Round a BUY marketable-limit price DOWN to the price tick.

    A BUY's ``price`` is the worst (highest) price it will accept (contract §4).
    Rounding UP would raise that ceiling and could permit a fill worse than the
    caller authorised; rounding DOWN toward the reference can only tighten the
    ceiling, never loosen it (contract §3/§8 -- direction is a Purp protective
    rule).
    """
    price = _require_decimal("price", price)
    return price.quantize(_price_step(meta), rounding=ROUND_DOWN)


def quantize_sell_limit(price: Decimal, meta: "MarketMetaLike") -> Decimal:
    """Round a SELL marketable-limit price UP to the price tick.

    A SELL's ``price`` is the worst (lowest) price it will accept (contract §4).
    Rounding DOWN would drop that floor and could permit a fill worse than the
    caller authorised; rounding UP toward the reference can only tighten the
    floor, never loosen it (contract §3/§8 -- direction is a Purp protective
    rule).
    """
    price = _require_decimal("price", price)
    return price.quantize(_price_step(meta), rounding=ROUND_UP)


def _to_ticks(name: str, value: Decimal, decimals: int) -> int:
    """Scale an exact Decimal by ``10^decimals`` and require an integral result.

    A non-integral residue means the value is finer than the venue's tick and
    scaling would silently lose precision, so it is rejected rather than
    truncated. Callers must quantize first (e.g. via :func:`quantize_size_down`).
    """
    with localcontext() as ctx:
        ctx.prec = _SCALE_PRECISION
        scaled = value.scaleb(decimals)
    integral = scaled.to_integral_value(rounding=ROUND_DOWN)
    if scaled != integral:
        raise ValueError(
            f"{name} {value} is not an exact multiple of the venue tick "
            f"(10^-{decimals}); quantize before converting to ticks"
        )
    return int(integral)


def size_to_ticks(size: Decimal, meta: "MarketMetaLike") -> int:
    """Convert a Decimal size to integer base ticks; residue raises."""
    size = _require_decimal("size", size)
    return _to_ticks("size", size, meta.size_decimals)


def price_to_ticks(price: Decimal, meta: "MarketMetaLike") -> int:
    """Convert a Decimal price to integer price ticks; residue raises."""
    price = _require_decimal("price", price)
    return _to_ticks("price", price, meta.price_decimals)


def ticks_to_size(ticks: int, meta: "MarketMetaLike") -> Decimal:
    """Convert integer base ticks back to an exact Decimal size."""
    if isinstance(ticks, bool) or not isinstance(ticks, int):
        raise TypeError("ticks must be an int")
    return Decimal(ticks).scaleb(-meta.size_decimals)


def ticks_to_price(ticks: int, meta: "MarketMetaLike") -> Decimal:
    """Convert integer price ticks back to an exact Decimal price."""
    if isinstance(ticks, bool) or not isinstance(ticks, int):
        raise TypeError("ticks must be an int")
    return Decimal(ticks).scaleb(-meta.price_decimals)


def _notional(size: Decimal, price: Decimal) -> Decimal:
    """Exact ``size * price`` at a pinned wide precision (no float, no rounding)."""
    with localcontext() as ctx:
        ctx.prec = _SCALE_PRECISION
        return +(size * price)


def enforce_minimums(size: Decimal, price: Decimal, meta: "MarketMetaLike") -> None:
    """Reject an order below the venue base or quote minimum.

    The binding floor is the **higher** of the two (contract §3): the base floor
    (``size >= min_base_amount``) and the quote floor (``size * price >=
    min_quote_amount``) are both enforced, so whichever bites first raises.
    """
    size = _require_decimal("size", size)
    price = _require_decimal("price", price)
    if size < meta.min_base_amount:
        raise BelowVenueMinimum(
            f"size {size} below min_base_amount {meta.min_base_amount}"
        )
    notional = _notional(size, price)
    if notional < meta.min_quote_amount:
        raise BelowVenueMinimum(
            f"notional {notional} below min_quote_amount {meta.min_quote_amount}"
        )


def check_within_caps(
    size: Decimal,
    price: Decimal,
    *,
    max_quantity: Decimal,
    max_notional: Decimal,
) -> None:
    """Reject a quantized order that exceeds an approved quantity / notional cap.

    Enforced *after* quantization so the guarantee is exact: the rounded size
    must not exceed ``max_quantity`` and ``size * price`` must not exceed
    ``max_notional``. A value exactly at a cap passes (strict ``>`` only).
    """
    size = _require_decimal("size", size)
    price = _require_decimal("price", price)
    max_quantity = _require_decimal("max_quantity", max_quantity)
    max_notional = _require_decimal("max_notional", max_notional)
    if size > max_quantity:
        raise ExceedsApprovedLimit(
            f"size {size} exceeds approved max_quantity {max_quantity}"
        )
    notional = _notional(size, price)
    if notional > max_notional:
        raise ExceedsApprovedLimit(
            f"notional {notional} exceeds approved max_notional {max_notional}"
        )
