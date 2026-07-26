"""Fixed-precision position accounting.

The rules encoded here are the ones that make a PnL number trustworthy:

- An **increase** moves the weighted-average entry price and realizes nothing.
- A **reduce** realizes PnL pro rata and leaves the entry price alone.
- A **reversal** is never implicit. Overfilling a reduce raises unless the
  caller explicitly opted in, because silently flipping a long into a short is
  the kind of accident that only shows up after it has cost money.

Every value is quantized once, at the boundary, so a long chain of fills cannot
accumulate rounding drift.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from .errors import ErrorCode, V1Error
from .models import Position
from .money import add, div, mul, neg, q, sub


OPPOSITE = {"long": "short", "short": "long"}

ZERO = q(Decimal(0))


@dataclass(frozen=True)
class PositionDelta:
    """The resulting state of a position after one fill is applied."""

    side: str
    quantity: Decimal
    entry_price: Decimal
    realized_pnl: Decimal
    fees_paid: Decimal
    closed: bool
    reversed_: bool
    # The price at which this fill closed part or all of the existing leg, and
    # how much it closed. The *fill* price, never the mark: an exit recorded
    # from the mark is not a price anyone traded at.
    exit_price: Decimal | None = None
    closed_quantity: Decimal = ZERO


def _invalid(message: str) -> V1Error:
    return V1Error(409, ErrorCode.VALIDATION_ERROR, message)


def _gross_pnl(side: str, quantity: Decimal, entry: Decimal, exit_price: Decimal) -> Decimal:
    """PnL realized by closing ``quantity`` of ``side`` opened at ``entry``."""
    if side == "long":
        return q(mul(quantity, sub(exit_price, entry)))
    return q(mul(quantity, sub(entry, exit_price)))


def apply_fill(
    position: Position | None,
    *,
    side: str,
    quantity: Decimal,
    price: Decimal,
    fee: Decimal,
    allow_reversal: bool = False,
) -> PositionDelta:
    """Apply one fill and return the position's resulting state.

    ``side`` is the direction of the *fill*, not of the existing position: a
    fill of ``short`` against a ``long`` position reduces it.
    """
    quantity = q(quantity)
    price = q(price)
    fee = q(fee)
    if side not in OPPOSITE:
        raise _invalid("fill side must be long or short")
    # ``_gross_pnl`` treats anything that is not "long" as short, so a row
    # spelled "buy" would silently invert the sign of every realized number.
    if position is not None and position.side not in OPPOSITE:
        raise _invalid("position side must be long or short")
    if quantity <= 0:
        raise _invalid("fill quantity must be positive")
    if price <= 0:
        raise _invalid("fill price must be positive")
    if fee < 0:
        raise _invalid("fill fee cannot be negative")

    # Opening a brand-new position.
    if position is None or q(position.quantity) == 0:
        return PositionDelta(
            side=side, quantity=quantity, entry_price=price,
            realized_pnl=q(neg(fee)), fees_paid=fee, closed=False, reversed_=False,
        )

    existing_quantity = q(position.quantity)
    existing_entry = q(position.entry_price)

    # Increasing an existing position: weighted-average the entry price.
    if side == position.side:
        total = q(add(existing_quantity, quantity))
        entry = q(
            div(
                add(
                    mul(existing_quantity, existing_entry),
                    mul(quantity, price),
                ),
                total,
            )
        )
        return PositionDelta(
            side=position.side, quantity=total, entry_price=entry,
            realized_pnl=q(neg(fee)), fees_paid=fee, closed=False, reversed_=False,
        )

    # Reducing, closing, or reversing.
    if quantity > existing_quantity and not allow_reversal:
        raise _invalid(
            "fill quantity exceeds the position; a reversal must be explicit"
        )

    closed_quantity = min(quantity, existing_quantity)
    realized = q(sub(_gross_pnl(position.side, closed_quantity, existing_entry, price), fee))

    if quantity < existing_quantity:
        return PositionDelta(
            side=position.side, quantity=q(sub(existing_quantity, quantity)),
            entry_price=existing_entry, realized_pnl=realized, fees_paid=fee,
            closed=False, reversed_=False,
            exit_price=price, closed_quantity=closed_quantity,
        )

    if quantity == existing_quantity:
        return PositionDelta(
            side=position.side, quantity=q(0), entry_price=existing_entry,
            realized_pnl=realized, fees_paid=fee, closed=True, reversed_=False,
            exit_price=price, closed_quantity=closed_quantity,
        )

    # Explicit reversal: close the old leg, open the remainder on the new side.
    return PositionDelta(
        side=side, quantity=q(sub(quantity, existing_quantity)), entry_price=price,
        realized_pnl=realized, fees_paid=fee, closed=False, reversed_=True,
        exit_price=price, closed_quantity=closed_quantity,
    )


def unrealized_pnl(position: Position, mark_price: Decimal) -> Decimal:
    """Mark-to-market PnL of an open position. A closed position has none."""
    quantity = q(position.quantity)
    if quantity == 0 or position.status == "closed":
        return q(0)
    return _gross_pnl(position.side, quantity, q(position.entry_price), q(mark_price))


def mark_to_market(position: Position, mark_price: Decimal) -> None:
    """Update mark price, notional and unrealized PnL in place."""
    mark = q(mark_price)
    if mark <= 0:
        raise _invalid("mark price must be positive")
    position.mark_price = mark
    position.notional = q(mul(q(position.quantity), mark))
    position.unrealized_pnl = unrealized_pnl(position, mark)
    position.updated_at = datetime.now(timezone.utc)


def apply_funding(position: Position, amount: Decimal) -> None:
    """Apply a signed funding amount. Negative means the position paid."""
    signed = q(amount)
    position.funding_paid = q(add(q(position.funding_paid), signed))
    position.realized_pnl = q(add(q(position.realized_pnl), signed))
    position.updated_at = datetime.now(timezone.utc)


def apply_delta(position: Position, delta: PositionDelta, *, mark_price: Decimal) -> None:
    """Write a computed delta back onto a position row, then re-check invariants.

    Every new value is computed and validated into locals first. The row is
    only written once nothing can still raise: a half-written position survives
    a retry and double-applies the same fill's PnL and fees.
    """
    mark = q(mark_price)
    if mark <= 0:
        raise _invalid("mark price must be positive")

    now = datetime.now(timezone.utc)
    was_flat = position.status == "closed" or q(position.quantity) == 0
    # The unique index on (vault, market) makes reusing a flat row for the next
    # position the normal path, so the previous position's exit and lifecycle
    # timestamps must not be allowed to survive into the new one.
    reopened = (was_flat or delta.reversed_) and not delta.closed

    if reopened:
        average_exit: Decimal | None = None
        exited_quantity = ZERO
        opened_at = now
        closed_at: datetime | None = None
    else:
        average_exit = (
            q(position.average_exit_price)
            if position.average_exit_price is not None
            else None
        )
        exited_quantity = q(position.exited_quantity)
        opened_at = position.opened_at
        closed_at = position.closed_at
        if delta.exit_price is not None and q(delta.closed_quantity) > 0:
            closed_now = q(delta.closed_quantity)
            exit_now = q(delta.exit_price)
            total_exited = q(add(exited_quantity, closed_now))
            if average_exit is None or exited_quantity <= 0:
                average_exit = exit_now
            else:
                average_exit = q(
                    div(
                        add(
                            mul(average_exit, exited_quantity),
                            mul(exit_now, closed_now),
                        ),
                        total_exited,
                    )
                )
            exited_quantity = total_exited

    side = delta.side
    entry_price = q(delta.entry_price)
    realized_pnl = q(add(q(position.realized_pnl), delta.realized_pnl))
    fees_paid = q(add(q(position.fees_paid), delta.fees_paid))

    if delta.closed:
        status = "closed"
        quantity = q(0)
        notional = q(0)
        unrealized = q(0)
        closed_at = now
    else:
        status = "open"
        quantity = q(delta.quantity)
        notional = q(mul(quantity, mark))
        unrealized = (
            _gross_pnl(side, quantity, entry_price, mark) if side in OPPOSITE else q(0)
        )

    _check_state(
        side=side, quantity=quantity, status=status,
        entry_price=entry_price, mark_price=mark, notional=notional,
    )

    position.side = side
    position.quantity = quantity
    position.entry_price = entry_price
    position.realized_pnl = realized_pnl
    position.fees_paid = fees_paid
    position.status = status
    position.mark_price = mark
    position.notional = notional
    position.unrealized_pnl = unrealized
    position.average_exit_price = average_exit
    position.exited_quantity = exited_quantity
    position.opened_at = opened_at
    position.closed_at = closed_at
    position.updated_at = now


def assert_invariants(position: Position) -> None:
    """Raise unless the position row is internally consistent.

    Called after every mutation. An accounting bug that corrupts a position is
    far cheaper to find here than in a NAV number three days later.
    """
    _check_state(
        side=position.side,
        quantity=q(position.quantity),
        status=position.status,
        entry_price=q(position.entry_price),
        mark_price=q(position.mark_price),
        notional=q(position.notional),
    )


def _check_state(
    *,
    side: str,
    quantity: Decimal,
    status: str,
    entry_price: Decimal,
    mark_price: Decimal,
    notional: Decimal,
) -> None:
    """The invariant check, expressed over plain values.

    Taking values rather than the row is what lets ``apply_delta`` validate a
    candidate state *before* any of it reaches the ``Position``.
    """
    if quantity < 0:
        raise _invalid("position quantity cannot be negative")
    if side not in OPPOSITE:
        raise _invalid("position side must be long or short")

    is_closed = status == "closed"
    if is_closed and quantity != 0:
        raise _invalid("a closed position cannot hold quantity")
    if not is_closed and quantity == 0:
        raise _invalid("an open position must hold quantity")

    if not is_closed:
        if entry_price <= 0:
            raise _invalid("an open position must have a positive entry price")
        if notional != q(mul(quantity, mark_price)):
            raise _invalid("position notional must equal quantity times mark price")
