"""The durable order and fill lifecycle store.

Every simulated fill lands here, and nothing else in the V1 runtime is allowed
to write an ``orders`` or ``fills`` row. Centralizing the writes is what makes
three otherwise-conflicting guarantees hold at once:

- **A duplicate fill is a no-op, not an error.** Venues and retries re-deliver
  the same ``venue_fill_id``; a store that raised would turn an ordinary
  redelivery into a failed execution, and one that appended would double-count
  the quantity and the fee.
- **A late fill never rewinds the order.** Status is *derived* from the
  quantities and may only ever advance along the ladder, so a fill that arrives
  behind the high-water ``sequence`` still contributes its quantity but cannot
  push a ``filled`` order back to ``partially_filled``.
- **A terminal order's status is immutable, its fills are not.** Once an order
  is filled, cancelled, rejected, failed or expired, that status is a
  historical fact. A fill that lands afterwards -- the ordinary cancel-versus-
  fill race at a real venue -- is still recorded, because the quantity and the
  fee moved whether or not the store writes them down. It simply cannot move
  the status.

The totals on an ``orders`` row are *derived*, never folded: every write
recomputes them from that order's ``fills`` rows under the order's row lock.
That is what makes the same batch replayed in a different order produce the
same row, and what stops two concurrent writers from each committing their own
private running total.

This module records orders and fills only. Position accounting lives in
``accounting`` and is wired to these rows by a later orchestration task.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from .errors import ErrorCode, V1Error
from .models import Fill, Order, TradeIntent, utcnow
from .money import add, div, mul, q, sub


ORDER_STATUSES = ("pending", "submitted", "partially_filled", "filled",
                  "cancelled", "rejected", "failed", "expired")
TERMINAL_STATUSES = frozenset({"filled", "cancelled", "rejected", "failed", "expired"})

EXECUTION_MODES = frozenset({"paper", "shadow"})
SIDES = frozenset({"long", "short"})
ACTIONS = frozenset({"open", "increase", "reduce", "close"})
TIMES_IN_FORCE = frozenset({"gtc", "ioc", "fok"})

# The statuses a fill can drive, in the only order they may be reached. A fill
# may move an order forwards along this ladder and never backwards, which is
# what makes an out-of-order fill safe to apply.
_FILL_LADDER = ("pending", "submitted", "partially_filled", "filled")
_RANK = {status: index for index, status in enumerate(_FILL_LADDER)}

# Legal non-fill transitions. A fill drives the ladder itself (see
# ``record_fill``); this map governs everything an operator or adapter asks for
# explicitly.
_ALLOWED = {
    "pending": frozenset({"submitted", "cancelled", "rejected", "failed", "expired"}),
    "submitted": frozenset(
        {"partially_filled", "filled", "cancelled", "rejected", "failed", "expired"}
    ),
    "partially_filled": frozenset({"filled", "cancelled", "failed", "expired"}),
}

ZERO = q(Decimal(0))

# Stamped on ``rejection_code`` when the venue's fills exceed the quantity that
# was ordered. The fills are still recorded -- they happened -- but a silent
# overfill would let position accounting open a multiple of the intended size.
OVERFILL_CODE = "overfill"

_ORDER_FIELDS = frozenset(Order.model_fields) - {"id"}

# Every ``Order`` column stored as ``Numeric(38, 18)``. An override lands in
# the column directly, so this is the one place a float or an unquantized
# decimal could otherwise get past ``money``.
_DECIMAL_FIELDS = frozenset({
    "quantity", "filled_quantity", "remaining_quantity", "notional",
    "limit_price", "average_fill_price", "fees_paid",
})


def _invalid(message: str, **details) -> V1Error:
    return V1Error(409, ErrorCode.VALIDATION_ERROR, message, details or None)


def _amount(fields: dict, name: str, fallback: Decimal | None) -> Decimal:
    """Pop a required money field, preferring an explicit override.

    A *missing* intent value means "not sized yet" and legitimately becomes
    zero. An override that spells out ``None`` is a caller mistake and has to
    say so with this module's typed error rather than escape as the decimal
    constructor's ``TypeError`` -- behind an endpoint that is a 500.
    """
    if name not in fields:
        return q(fallback) if fallback is not None else ZERO
    value = fields.pop(name)
    if value is None:
        raise _invalid(f"order {name} cannot be null", **{name: None})
    return q(value)


def _overrides(fields: dict) -> dict:
    """Quantize the money fields among whatever overrides are left."""
    return {
        name: q(value) if name in _DECIMAL_FIELDS and value is not None else value
        for name, value in fields.items()
    }


def create_order(session: Session, *, intent: TradeIntent, venue: str, **fields) -> Order:
    """Create the ``pending`` order that will carry ``intent`` to a venue.

    ``venue`` names the pricing book. It is separate from ``execution_mode``,
    which is the database-level "no real order" gate: a shadow order names the
    real venue it shadows, so the venue string can never be the safety check.

    Anything in ``fields`` that the whitelist accepts and the derivations below
    do not consume is an explicit override and wins over the value derived from
    ``intent``: a caller that names a field gets the value it named. The whole
    row is assembled as one dict for exactly that reason -- splatting the
    leftovers alongside a hand-written keyword made eight legitimate field
    names ``TypeError`` at the constructor instead.
    """
    if intent.id is None:
        raise _invalid("trade intent must be persisted before an order is created")

    unknown = set(fields) - _ORDER_FIELDS
    if unknown:
        # Silently dropping a misspelled override would create an order that
        # does not say what the caller asked for.
        raise _invalid("unknown order field", fields=sorted(unknown))

    execution_mode = fields.pop("execution_mode", "paper")
    if execution_mode not in EXECUTION_MODES:
        raise _invalid("execution mode must be paper or shadow", execution_mode=execution_mode)
    if execution_mode == "shadow" and not venue:
        raise _invalid("a shadow order must name the venue it shadows")

    quantity = _amount(fields, "quantity", intent.requested_quantity)
    if quantity < 0:
        raise _invalid("order quantity cannot be negative")
    notional = _amount(fields, "notional", intent.requested_notional)

    side = fields.pop("side", intent.side)
    if side not in SIDES:
        raise _invalid("order side must be long or short", side=side)
    action = fields.pop("action", intent.action)
    if action not in ACTIONS:
        raise _invalid("order action must be open, increase, reduce or close", action=action)
    time_in_force = fields.pop("time_in_force", intent.time_in_force)
    if time_in_force not in TIMES_IN_FORCE:
        raise _invalid("order time in force must be gtc, ioc or fok",
                       time_in_force=time_in_force)
    status = fields.pop("status", "pending")
    if status not in ORDER_STATUSES:
        raise _invalid("unknown order status", status=status)

    limit_price = fields.pop("limit_price", intent.limit_price)

    values = {
        "trade_intent_id": intent.id,
        "vault_id": intent.vault_id,
        "agent_id": intent.agent_id,
        "execution_mode": execution_mode,
        "venue": venue,
        "market": fields.pop("market", intent.market),
        "side": side,
        "action": action,
        "order_type": fields.pop("order_type", intent.order_type),
        "time_in_force": time_in_force,
        "reduce_only": fields.pop("reduce_only", intent.reduce_only),
        "quantity": quantity,
        "filled_quantity": ZERO,
        "remaining_quantity": quantity,
        "notional": notional,
        "limit_price": q(limit_price) if limit_price is not None else None,
        "fees_paid": ZERO,
        "sequence": 0,
        "status": status,
        "updated_at": utcnow(),
    }
    values.update(_overrides(fields))

    order = Order(**values)
    session.add(order)
    # The unique fill index is on ``(order_id, venue_fill_id)``, so the order
    # needs its identity before any fill can be deduplicated against it.
    session.flush()
    return order


def record_fill(
    session: Session,
    order: Order,
    *,
    venue_fill_id: str,
    quantity,
    price,
    fee,
    is_maker: bool,
    filled_at: datetime,
    sequence: int,
) -> Fill | None:
    """Record one fill against ``order``, or return ``None`` if it is a replay.

    Returning ``None`` rather than raising is deliberate: a venue re-delivering
    a fill it already sent is normal traffic, not a failure, and the caller
    must be able to retry a partially-applied batch without either
    double-counting the quantity or aborting the run. The row lock taken below
    is also what serializes the deduplicating read against the insert, so two
    writers cannot both find the ``venue_fill_id`` absent.
    """
    if order.id is None:
        raise _invalid("order must be persisted before a fill is recorded")
    if not venue_fill_id:
        raise _invalid("a fill must carry a venue fill id")
    if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
        raise _invalid("fill sequence must be a non-negative integer")

    quantity = q(quantity)
    price = q(price)
    fee = q(fee)
    if quantity <= 0:
        raise _invalid("fill quantity must be positive")
    if price <= 0:
        raise _invalid("fill price must be positive")
    if fee < 0:
        raise _invalid("fill fee cannot be negative")

    # Everything below runs under the order's row lock, including the
    # deduplicating read and the recomputation of the totals.
    _lock_order(session, order)

    existing = session.exec(
        select(Fill.id).where(
            Fill.order_id == order.id, Fill.venue_fill_id == venue_fill_id
        )
    ).first()
    if existing is not None:
        return None

    recorded = Fill(
        order_id=order.id,
        venue_fill_id=venue_fill_id,
        quantity=quantity,
        price=price,
        notional=q(mul(quantity, price)),
        fee=fee,
        is_maker=is_maker,
        sequence=sequence,
        filled_at=filled_at,
    )
    session.add(recorded)
    # The totals below are read back out of the ``fills`` rows, so this fill
    # has to be on the database before they are computed.
    session.flush()

    _derive_order_from_fills(session, order, sequence=sequence)
    session.add(order)
    session.flush()
    return recorded


def _lock_order(session: Session, order: Order) -> None:
    """Take the order's row lock and adopt what another writer may have moved.

    ``SELECT ... FOR UPDATE`` serializes concurrent writers on PostgreSQL.
    Without it, two sessions each compute a total from their own snapshot and
    the later commit silently drops the other's quantity -- both ``fills`` rows
    survive while the order claims only one of them. It is a no-op on SQLite,
    so the suite proves the recomputation rather than the lock itself.

    Only ``status`` and ``sequence`` are adopted from the locked row: they are
    the two values this module reads that another writer can move. The totals
    are recomputed from the ``fills`` rows under the same lock and ``quantity``
    is fixed at creation, so nothing else in the caller's snapshot can be stale
    in a way that survives. Refreshing the whole ORM row instead would
    overwrite the caller's live object rather than merely inform it.
    """
    locked = session.exec(
        select(Order.status, Order.sequence)
        .where(Order.id == order.id)
        .with_for_update()
    ).first()
    if locked is None:
        raise _invalid("order must be persisted before a fill is recorded")
    order.status = locked.status
    order.sequence = max(order.sequence, locked.sequence)


def _fill_totals(session: Session, order: Order) -> tuple[Decimal, Decimal, Decimal]:
    """Sum this order's persisted fills into (quantity, fee, notional).

    The columns are read directly rather than through ``Fill`` entities. An
    entity read is served from the session's *weak* identity map for whichever
    rows are still referenced and re-read from the database for the rest, so
    the totals would silently depend on garbage collection -- and it would
    refresh the ``Fill`` the caller is holding. Reading every row the same way
    makes the totals a function of the persisted rows and nothing else.

    Summing in Python rather than with ``SUM()`` keeps the arithmetic inside
    ``money``'s pinned context, where addition is exact and therefore
    independent of the order the rows come back in.
    """
    rows = session.exec(
        select(Fill.quantity, Fill.fee, Fill.notional).where(Fill.order_id == order.id)
    ).all()
    quantity, fee, notional = ZERO, ZERO, ZERO
    for row in rows:
        quantity = add(quantity, row.quantity)
        fee = add(fee, row.fee)
        notional = add(notional, row.notional)
    return q(quantity), q(fee), q(notional)


def _derive_order_from_fills(session: Session, order: Order, *, sequence: int) -> None:
    """Recompute the order's totals from its fills and re-derive its status.

    Deriving rather than folding is what makes the result independent of the
    order the fills arrived in. A running average folded out of its own
    previous, already-quantized output re-rounds once per fill, so the same
    batch replayed in another order lands up to an ulp away -- no money is
    lost, but the stored ``average_fill_price`` then disagrees with any
    reconciliation job that recomputes VWAP from the ``fills`` rows, and a
    replay is not reproducible. Summing the persisted notionals instead gives
    the exact quantity-weighted mean from any arrival order.

    Quantities are unconditionally cumulative -- a fill that arrives behind the
    high-water ``sequence`` is still a real fill and its quantity and fee are
    real costs. Only the *status* is order-sensitive, and it is handled by
    deriving the status from the totals and refusing to move backwards along
    the ladder; that way "apply late quantities", "never regress" and "a
    terminal order's status is immutable" cannot contradict each other.
    """
    filled, fees, notional = _fill_totals(session, order)
    ordered = q(order.quantity)

    order.filled_quantity = filled
    order.remaining_quantity = q(_sub_floor(ordered, filled))
    # Guarded because an order can hold fills totalling nothing only if it
    # holds none at all, and a VWAP of no fills is not zero, it is absent.
    order.average_fill_price = q(div(notional, filled)) if filled > 0 else None
    order.fees_paid = fees
    order.sequence = max(order.sequence, sequence)
    order.updated_at = utcnow()

    # An order with no quantity yet (sized by notional alone) has nothing to
    # complete, so ``remaining == 0`` there means "unknown", not "done".
    complete = ordered > 0 and filled >= ordered
    if complete and filled > ordered:
        # A venue restating a fill under a fresh ``venue_fill_id`` deduplicates
        # against nothing and lands twice. Recording that silently would let the
        # position accounting wired on top of these rows open a multiple of the
        # requested size with nothing anywhere having complained, so the excess
        # is recorded *and* flagged.
        order.rejection_code = OVERFILL_CODE
    target = "filled" if complete else "partially_filled"
    if _RANK[target] > _RANK.get(order.status, _RANK["filled"]):
        _set_status(order, target)


def _sub_floor(left: Decimal, right: Decimal) -> Decimal:
    """``left - right`` floored at zero. An overfill leaves nothing remaining."""
    difference = sub(left, right)
    return difference if difference > 0 else ZERO


def transition(session: Session, order: Order, new_status: str) -> None:
    """Move ``order`` to ``new_status``, refusing to edit a terminal order.

    Re-asserting the status the order already has is a no-op, including when
    that status is terminal: adapters and reconciliation jobs re-report the
    same outcome routinely, and turning a redelivered report into a 409 would
    make an idempotent caller impossible to write. Anything that would actually
    *leave* a terminal status raises -- a filled order is a historical fact.
    """
    if new_status not in ORDER_STATUSES:
        raise _invalid("unknown order status", status=new_status)
    if new_status == order.status:
        return
    if order.status in TERMINAL_STATUSES:
        raise _invalid(
            "a terminal order cannot change status",
            status=order.status,
            requested=new_status,
        )
    if new_status not in _ALLOWED.get(order.status, frozenset()):
        raise _invalid(
            "illegal order status transition",
            status=order.status,
            requested=new_status,
        )
    _set_status(order, new_status)
    session.add(order)


def _set_status(order: Order, new_status: str) -> None:
    """Write a status and the timestamps that go with it. No validation here."""
    now = utcnow()
    order.status = new_status
    if new_status == "submitted" and order.submitted_at is None:
        order.submitted_at = now
    if new_status in TERMINAL_STATUSES and order.completed_at is None:
        order.completed_at = now
    order.updated_at = now
