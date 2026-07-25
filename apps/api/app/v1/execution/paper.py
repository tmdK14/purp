"""The paper execution adapter: a simulated venue that keeps a real ledger.

A paper vault is the product, not a rehearsal for it. Its fills are priced by
the documented model, recorded through the order store, and settled into the
same ``positions`` rows and the same ``vaults.cash_balance`` a track record
will be computed from. Nothing public reads that column yet; the point is that
when something does, it will find a number the ordinary write path produced,
rather than one assembled for display -- which is what a developer deciding
whether to risk real capital would need it to be.

The adapter is deliberately incurious about market data: it prices from the
``BookQuote`` on the request and never looks one up. See ``interface`` for why.
"""
from __future__ import annotations

from decimal import Decimal

from sqlmodel import Session, select

from ..accounting import apply_delta, apply_fill, assert_invariants
from ..errors import ErrorCode, V1Error
from ..models import Fill, Order, Position, TradeIntent, Vault, utcnow
from ..money import add, mul, q, qs
from ..observability.metrics import (
    EXECUTION_FAILURES_TOTAL,
    PAPER_FILLS_TOTAL,
    PAPER_ORDERS_TOTAL,
)
from ..orders import TERMINAL_STATUSES, create_order, record_fill, transition
from .interface import Balance, FillResult, OrderRequest, OrderResult
from .model import BookQuote, PriceQuote, price_limit_order, price_market_order


ZERO = q(Decimal(0))

# The order types the simulator can price. A stop or a trailing order is not
# refused because it is exotic but because nothing here models a trigger, and
# an untriggered order silently filled at market is a fabricated track record.
ORDER_TYPES = frozenset({"market", "limit"})

OPPOSITE = {"long": "short", "short": "long"}

# The actions whose fill runs against the position rather than with it.
CLOSING_ACTIONS = frozenset({"reduce", "close"})

# One fill window per submission, so the fill's identity is a function of the
# order it belongs to. A retry that re-submits the same order deduplicates in
# ``record_fill`` instead of double-counting.
FILL_SEQUENCE = 1

# Results are built by reading these columns back out of the database rather
# than off the ORM objects this module happens to be holding, for the same
# reason ``orders`` derives its totals that way: an entity read is served from
# the session's *weak* identity map for whichever rows are still referenced
# and re-read for the rest, so what an adapter reported would otherwise depend
# on garbage collection. A result is a statement about the persisted row.
_ORDER_COLUMNS = (
    "id", "trade_intent_id", "vault_id", "execution_mode", "venue", "market",
    "action", "side", "order_type", "status", "quantity", "filled_quantity",
    "remaining_quantity", "average_fill_price", "fees_paid", "rejection_code",
)
_FILL_COLUMNS = (
    "id", "order_id", "venue_fill_id", "quantity", "price", "notional", "fee",
    "is_maker", "sequence", "filled_at",
)


def _invalid(message: str, **details) -> V1Error:
    return V1Error(409, ErrorCode.VALIDATION_ERROR, message, details or None)


def _quantity(value: object) -> Decimal:
    """Quantize a caller-supplied size, or refuse it the way this module does.

    Typed ``object`` because the whole point is that a caller may hand this
    anything. ``money`` rejects a float by type and a word by operation, and it
    is right to: a float size would carry a binary artifact into a
    ``Numeric(38, 18)`` column. But a badly typed size is a caller mistake, and
    this module's principle is that a caller mistake must not surface as a 500
    -- so the refusal is converted here rather than escaping as ``ValueError``.
    """
    try:
        return q(value)
    except (TypeError, ValueError, ArithmeticError) as error:
        raise _invalid("order quantity must be a decimal amount") from error


def fill_direction(action: str, side: str) -> str:
    """Map ``(action, side)`` to the direction the fill actually trades.

    ``side`` describes the *position*; ``action`` describes what is being done
    to it. Opening or increasing a short sells; reducing or closing one buys.
    Phase 2 collapsed this into a single ``buy``/``sell`` field, which could
    not express "reduce a short" without the caller inverting it by hand -- so
    the mapping is written down once, here, and never inlined.
    """
    if side not in OPPOSITE:
        raise _invalid("order side must be long or short", side=side)
    if action in CLOSING_ACTIONS:
        return OPPOSITE[side]
    if action in {"open", "increase"}:
        return side
    raise _invalid("order action must be open, increase, reduce or close", action=action)


class PaperExecutionAdapter:
    """Simulated execution that owns the vault's simulated collateral."""

    execution_mode = "paper"
    default_venue = "paper"
    # Whether this adapter keeps simulated ``Position`` rows. Shadow does not,
    # which is the only reason a close may fall back to the caller's intent for
    # direction. Paper always has a row, so it must never take that fallback.
    holds_positions = True

    def __init__(self, session: Session, vault: Vault, *, venue: str | None = None) -> None:
        if vault.id is None:
            raise _invalid("vault must be persisted before it can execute")
        self.session = session
        self.vault = vault
        # Instance attribute rather than the class one so that the venue a
        # shadow adapter names -- the real book it mirrors -- can differ per
        # deployment without subclassing again.
        self.venue = self.default_venue if venue is None else venue

    # --- reads ------------------------------------------------------------

    def get_balance(self, vault_id: int) -> Balance:
        self._own(vault_id)
        return Balance(
            vault_id=vault_id,
            asset=self.vault.base_asset,
            cash=q(self.vault.cash_balance),
        )

    def get_positions(self, vault_id: int) -> list[Position]:
        """The vault's open positions. A flat row is not a position."""
        self._own(vault_id)
        return list(
            self.session.exec(
                select(Position)
                .where(Position.vault_id == vault_id, Position.status == "open")
                .order_by(Position.market)
            )
        )

    def get_order(self, order_id: int) -> OrderResult:
        return self._result(self._order_row(order_id))

    def get_fills(self, order_id: int) -> list[FillResult]:
        return self._fill_results(self._order_row(order_id).id)

    # --- writes -----------------------------------------------------------

    def submit_order(self, request: OrderRequest) -> OrderResult:
        """Create, price, fill and settle one order in a single transaction.

        The whole call is one unit of work: if settlement refuses the fill --
        an oversized close that would silently reverse a position, say -- the
        order and the fill go back with it. The caller owns the transaction and
        must roll it back, exactly as it would for any other failed write.
        """
        return self._submit(request, side=None)

    def _submit(self, request: OrderRequest, *, side: str | None) -> OrderResult:
        """The submission path, with the traded leg optionally named.

        ``side`` is ``None`` for an ordinary submission, which takes the leg
        from the intent exactly as ``create_order`` would. ``close_position``
        passes the side of the position row it is flattening, so that the size
        of a close and its direction can never be read from two different
        places. It is deliberately not a parameter of ``submit_order``: a
        public override would spread that same confusion across every order
        instead of removing it from the one call that had it.
        """
        intent = request.intent
        book = request.book
        if not isinstance(book, BookQuote):
            raise _invalid("an order must carry the book it was approved against")
        # ``synthesize_book`` refuses these, but a hand-built ``BookQuote``
        # never passes through it. A non-positive reference price divides by
        # zero inside the pricing model -- a 500 behind an endpoint -- and a
        # non-positive mark reached settlement, where it raised only for a
        # paper vault and was recorded without complaint for a shadow one.
        if book.bid <= 0 or book.ask <= 0 or book.mark <= 0:
            raise _invalid("book prices must be positive")
        # A crossed book is not a market. Filled, it prints a buy below the bid
        # it could have sold into; nothing downstream ever sees both sides of
        # the book at once, so this is the only place it can be caught.
        if book.bid > book.ask:
            raise _invalid("book bid cannot exceed its ask")
        if intent.vault_id != self.vault.id:
            raise _invalid("intent belongs to another vault", vault_id=intent.vault_id)
        if intent.order_type not in ORDER_TYPES:
            raise _invalid("order type must be market or limit",
                           order_type=intent.order_type)
        quantity = _quantity(request.quantity)
        if quantity <= 0:
            raise _invalid("order quantity must be positive")

        try:
            order = create_order(
                self.session,
                intent=intent,
                venue=request.venue or self.venue,
                execution_mode=self.execution_mode,
                side=intent.side if side is None else side,
                quantity=quantity,
                notional=q(mul(quantity, book.mark)),
                client_order_id=request.client_order_id,
            )
            transition(self.session, order, "submitted")

            direction = fill_direction(order.action, order.side)
            quote = self._price(book, order=order, direction=direction, quantity=quantity)
            filled = q(quote.fillable_quantity) if quote is not None else ZERO

            # Fill-or-kill is all or nothing: a partial fill is not a smaller
            # version of the order the agent asked for, it is a different order.
            if quote is None or filled <= 0 or (order.time_in_force == "fok" and filled < quantity):
                self._retire_unfilled(order)
                self.session.flush()
                PAPER_ORDERS_TOTAL.labels(fill_status="unfilled").inc()
                return self._result(order)

            record_fill(
                self.session,
                order,
                venue_fill_id=f"sim-{order.id}-{FILL_SEQUENCE}",
                quantity=filled,
                price=quote.fill_price,
                fee=quote.fee,
                is_maker=quote.is_maker,
                filled_at=request.filled_at or utcnow(),
                sequence=FILL_SEQUENCE,
            )
            PAPER_FILLS_TOTAL.labels(result="success").inc()
            self._settle(order, direction=direction, quote=quote, book=book)

            # Immediate-or-cancel keeps what filled and kills the rest; anything
            # else rests, which for this one-window simulator means it simply
            # stays open until a later window or an explicit cancel.
            if (
                order.time_in_force == "ioc"
                and order.status not in TERMINAL_STATUSES
                and q(order.remaining_quantity) > 0
            ):
                transition(self.session, order, "cancelled")

            self.session.flush()
        except Exception:
            EXECUTION_FAILURES_TOTAL.labels(result="failure").inc()
            raise
        PAPER_ORDERS_TOTAL.labels(
            fill_status="partial" if filled < quantity else "filled"
        ).inc()
        return self._result(order)

    def cancel_order(self, order_id: int) -> OrderResult:
        """Cancel an order, or report why it could not be cancelled.

        A terminal order is returned as it stands rather than raising: a cancel
        racing a fill is ordinary venue traffic, and the caller can see from
        the returned status that the cancel did not take. Raising would make an
        idempotent retry impossible to write.
        """
        order = self._order_row(order_id)
        if order.status not in TERMINAL_STATUSES:
            transition(self.session, order, "cancelled")
            self.session.flush()
        return self._result(order)

    def close_position(
        self,
        vault_id: int,
        market: str,
        *,
        intent: TradeIntent,
        book: BookQuote,
        quantity: Decimal | None = None,
    ) -> OrderResult:
        """Submit the order that flattens ``market`` for this vault.

        ``intent`` and ``book`` are required keyword arguments: keyword so the
        call still reads as "flatten this market for this vault", required
        because a defaulted pair would turn the two-argument call the interface
        appears to offer into a runtime 409 rather than a ``TypeError`` at the
        caller's own call site. Neither can be conjured here:

        - ``orders.trade_intent_id`` is a non-null foreign key, so an order
          cannot exist without an intent row that authorized it, and this
          module is not allowed to author one.
        - ``book`` is the market data risk approved. Fetching one here is the
          exact failure this seam exists to prevent (see ``interface``).

        ``quantity`` defaults to whatever the open position holds. A shadow
        vault keeps no simulated position, so its caller passes the size it
        wants flattened instead.

        The *direction* is read from the same position row as the size, never
        from ``intent.side``. ``side`` names the traded direction in
        ``fill_direction`` and the held direction in a ``Position``, so a
        caller passing the opposite one is an ordinary slip -- and taking the
        two from different places turned that slip into a fill that doubled
        the exposure it was asked to flatten. Flattening a market has exactly
        one answer, and the position row is the only place it is written down.
        """
        self._own(vault_id)
        if intent.market != market:
            raise _invalid("intent does not name this market", market=market)
        if intent.action != "close":
            raise _invalid("a close must carry a closing intent", action=intent.action)

        position = self._open_position(market)
        if self.holds_positions and position is None:
            # Refused before any sizing, because the only reason this method may
            # fall back to ``intent.side`` is that the adapter holds no rows at
            # all. Sizing first let an explicit ``quantity`` walk past the
            # emptiness check and open a fresh reversed leg under an order row
            # that said ``action='close'``.
            raise _invalid("no open position to close", market=market)

        open_size = q(position.quantity) if position is not None else None
        if quantity is None:
            size = open_size if open_size is not None else ZERO
        else:
            size = _quantity(quantity)
            if size <= 0:
                raise _invalid(
                    "a close size must be positive", market=market, requested=qs(size)
                )
            if open_size is not None and size > open_size:
                # Closing more than is held is a reversal wearing a close's
                # clothes. Reversal has its own explicit, tested path.
                raise _invalid(
                    "a close cannot exceed the open position",
                    market=market,
                    requested=qs(size),
                    open_quantity=qs(open_size),
                )
        if size <= 0:
            raise _invalid("no open position to close", market=market)

        return self._submit(
            OrderRequest(
                intent=intent,
                book=book,
                quantity=size,
                venue=self.venue,
                client_order_id="",
            ),
            # A shadow vault holds no simulated position, so there is no row to
            # read and its caller's intent is all there is. A paper vault always
            # has one here -- the guard above guarantees it.
            side=position.side if position is not None else intent.side,
        )

    # --- pricing and settlement ------------------------------------------

    def _price(
        self, book: BookQuote, *, order: Order, direction: str, quantity: Decimal
    ) -> PriceQuote | None:
        """Price one fill window, or return ``None`` when nothing fills.

        ``is_buy`` is the pricing model's parameter, not this layer's
        vocabulary: a fill in the ``long`` direction lifts the ask and one in
        the ``short`` direction hits the bid. The mapping is spelled out here
        so that Phase 2's ``buy``/``sell`` never comes back as a local
        convention.
        """
        is_buy = direction == "long"
        if order.order_type == "limit":
            if order.limit_price is None:
                raise _invalid("a limit order must carry a limit price")
            return price_limit_order(
                book, is_buy=is_buy, quantity=quantity, limit_price=q(order.limit_price)
            )
        return price_market_order(book, is_buy=is_buy, quantity=quantity)

    def _settle(
        self, order: Order, *, direction: str, quote: PriceQuote, book: BookQuote
    ) -> None:
        """Apply the fill to the vault's position and its simulated collateral.

        Overridden to a no-op by the shadow adapter. Everything that feeds a
        public performance number is written here and nowhere else, so that
        "shadow moves no money" is one method rather than an audit of the
        whole class.
        """
        position = self._position_row(order.market)
        delta = apply_fill(
            position,
            side=direction,
            quantity=quote.fillable_quantity,
            price=quote.fill_price,
            fee=quote.fee,
        )
        if position is None:
            position = Position(
                vault_id=order.vault_id,
                agent_id=order.agent_id,
                market=order.market,
                side=direction,
            )
        apply_delta(position, delta, mark_price=book.mark)
        assert_invariants(position)
        self.session.add(position)

        # ``delta.realized_pnl`` is already net of this fill's fee, so this one
        # line both charges the fee and credits what closing a leg realized.
        # Nothing is debited for opening: collateral backs a perpetual
        # position, it is not spent on it. Margin is a risk question, and the
        # risk engine owns it.
        self.vault.cash_balance = q(add(q(self.vault.cash_balance), delta.realized_pnl))
        self.vault.updated_at = utcnow()
        self.session.add(self.vault)
        self.session.flush()

        # Every settlement observes NAV. Shadow never reaches here -- its
        # ``_settle`` is a no-op -- so shadow activity leaves no snapshot.
        from ..vaults.nav import record_snapshot

        record_snapshot(
            self.session,
            self.vault,
            now=utcnow(),
            trigger="position_close" if delta.closed else "fill",
        )

    def _retire_unfilled(self, order: Order) -> None:
        """Decide what an order that filled nothing becomes.

        A resting ``gtc`` order is still live and stays ``submitted``. An
        ``ioc`` or ``fok`` order had exactly one window to fill and missed it.
        """
        if order.time_in_force in {"ioc", "fok"}:
            transition(self.session, order, "cancelled")

    # --- helpers ----------------------------------------------------------

    def _own(self, vault_id: int) -> None:
        """An adapter bound to one vault must never answer for another."""
        if vault_id != self.vault.id:
            raise _invalid("adapter is bound to another vault", vault_id=vault_id)

    def _order_row(self, order_id: int) -> Order:
        order = self.session.get(Order, order_id)
        if order is None or order.vault_id != self.vault.id:
            raise _invalid("order does not belong to this vault", order_id=order_id)
        return order

    def _position_row(self, market: str) -> Position | None:
        """The vault's row for ``market``, open or flat.

        A flat row is returned rather than filtered out because the unique
        index on (vault, market) makes reusing it the normal way the next
        position is opened.
        """
        return self.session.exec(
            select(Position).where(
                Position.vault_id == self.vault.id, Position.market == market
            )
        ).one_or_none()

    def _open_position(self, market: str) -> Position | None:
        """The vault's *open* leg in ``market``, or nothing.

        Returned whole rather than as a quantity so that a close takes its size
        and its direction from one row read once. Two reads could disagree.
        """
        position = self._position_row(market)
        if position is None or position.status != "open" or q(position.quantity) <= 0:
            return None
        return position

    def _fill_results(self, order_id: int) -> list[FillResult]:
        rows = self.session.exec(
            select(*(getattr(Fill, name) for name in _FILL_COLUMNS))
            .where(Fill.order_id == order_id)
            .order_by(Fill.sequence, Fill.id)
        ).all()
        return [
            FillResult(
                fill_id=row.id,
                order_id=row.order_id,
                venue_fill_id=row.venue_fill_id,
                quantity=q(row.quantity),
                price=q(row.price),
                notional=q(row.notional),
                fee=q(row.fee),
                is_maker=bool(row.is_maker),
                sequence=row.sequence,
                filled_at=row.filled_at,
            )
            for row in rows
        ]

    def _result(self, order: Order) -> OrderResult:
        # Pending writes have to reach the database before the row can be read
        # back from it.
        self.session.flush()
        row = self.session.exec(
            select(*(getattr(Order, name) for name in _ORDER_COLUMNS))
            .where(Order.id == order.id)
        ).one()
        return OrderResult(
            order_id=row.id,
            trade_intent_id=row.trade_intent_id,
            vault_id=row.vault_id,
            execution_mode=row.execution_mode,
            venue=row.venue,
            market=row.market,
            action=row.action,
            side=row.side,
            order_type=row.order_type,
            status=row.status,
            quantity=q(row.quantity),
            filled_quantity=q(row.filled_quantity),
            remaining_quantity=q(row.remaining_quantity),
            average_fill_price=(
                q(row.average_fill_price) if row.average_fill_price is not None else None
            ),
            fees_paid=q(row.fees_paid),
            rejection_code=row.rejection_code,
            fills=tuple(self._fill_results(row.id)),
        )
