"""The documented V1 liquidity, slippage and fee model.

Every function here is a pure, deterministic function of its arguments. There
is no randomness and no wall-clock read, so a fill can be reproduced exactly
from the snapshot row that produced it -- which is what makes a paper track
record auditable rather than merely plausible.

The model is intentionally pessimistic: it always charges a spread, always
charges impact, and always charges a fee. A paper result that flatters the
agent is worse than useless, because it is the number a developer will use to
decide whether to risk real capital.

See ``docs/v1/execution-model.md`` for the normative description.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..money import MONEY_SCALE, add, bps, div, dsqrt, mul, q, sub, working_context


# --- model constants ------------------------------------------------------
# Deliberately module-level and explicit rather than configuration, so a paper
# track record cannot be quietly improved by editing a settings row.

SYNTHETIC_SPREAD_BPS = Decimal("8")
"""Full spread assumed when top-of-book is unavailable but mark is fresh."""

PARTICIPATION_RATE = Decimal("0.0005")
"""Fraction of rolling 24h volume assumed available in one fill window."""

BASE_IMPACT_BPS = Decimal("1")
LINEAR_IMPACT_BPS = Decimal("40")
SQRT_IMPACT_BPS = Decimal("25")
MAX_MODEL_SLIPPAGE_BPS = Decimal("500")

TAKER_FEE_BPS = Decimal("5")
MAKER_FEE_BPS = Decimal("2")

_BPS_DENOMINATOR = Decimal(10000)


@dataclass(frozen=True)
class BookQuote:
    """Top of book for one market at one instant."""

    bid: Decimal
    ask: Decimal
    mark: Decimal
    recent_volume: Decimal
    synthetic: bool


@dataclass(frozen=True)
class PriceQuote:
    """The simulated outcome of one fill window."""

    reference_price: Decimal
    fill_price: Decimal
    slippage_bps: Decimal
    fillable_quantity: Decimal
    fee: Decimal
    is_maker: bool


def synthesize_book(
    mark: Decimal,
    bid: Decimal | None,
    ask: Decimal | None,
    recent_volume: Decimal,
) -> BookQuote:
    """Return a usable two-sided book, synthesizing one if the venue lacks it.

    A one-sided book is treated as absent: pricing a sell from a real bid while
    pricing a buy from a synthetic ask would make the two directions
    inconsistent with each other.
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


def _fillable(quantity: Decimal, reference_price: Decimal, recent_volume: Decimal) -> Decimal:
    """Clamp the requested quantity to what one window can absorb."""
    liquidity = window_liquidity(recent_volume)
    if liquidity <= 0:
        return q(0)
    max_quantity = q(div(liquidity, reference_price))
    return q(min(quantity, max_quantity))


def _fee(fill_price: Decimal, quantity: Decimal, *, is_maker: bool) -> Decimal:
    rate = MAKER_FEE_BPS if is_maker else TAKER_FEE_BPS
    # ``copy_abs`` rather than ``abs``: the unary operator rounds to the
    # ambient context, which would reintroduce caller-dependent results.
    notional = mul(fill_price, quantity).copy_abs()
    return q(div(mul(notional, rate), _BPS_DENOMINATOR))


def _impacted_price(
    book: BookQuote, *, is_buy: bool, quantity: Decimal, reference: Decimal
) -> tuple[Decimal, Decimal]:
    """Return ``(price, slippage_bps)`` for filling ``quantity`` at ``reference``."""
    notional = q(mul(reference, quantity))
    impact = slippage_bps(notional, book.recent_volume)
    adjustment = bps(reference, impact)
    price = q(add(reference, adjustment)) if is_buy else q(sub(reference, adjustment))
    return price, impact


def _size_from_quanta(units: int) -> Decimal:
    with working_context():
        return q(Decimal(units).scaleb(-MONEY_SCALE))


def _largest_size_within_limit(
    book: BookQuote, *, is_buy: bool, quantity: Decimal, reference: Decimal, limit: Decimal
) -> Decimal:
    """Largest quantized size whose own impact keeps the price inside ``limit``.

    Modeled impact is monotone non-decreasing in size, so the acceptable sizes
    form a prefix of the quantized range and a plain bisection over whole
    quanta finds the boundary exactly. The search is integer-only and reads no
    clock, so the same inputs always yield the same size.
    """
    def fits(units: int) -> bool:
        price, _ = _impacted_price(
            book, is_buy=is_buy, quantity=_size_from_quanta(units), reference=reference
        )
        return price <= limit if is_buy else price >= limit

    # ``scaleb`` rounds to the ambient context, so pin it: a caller running
    # at a narrow precision must not get a different search bound, and so a
    # different fill, from the same order.
    with working_context():
        high = int(q(quantity).scaleb(MONEY_SCALE))
    if high <= 0:
        return q(0)
    if fits(high):
        return q(quantity)
    low = 0
    if not fits(low):
        # Even the base impact breaches the limit: nothing fills at this price.
        return q(0)
    while high - low > 1:
        middle = (low + high) // 2
        if fits(middle):
            low = middle
        else:
            high = middle
    return _size_from_quanta(low)


def price_market_order(
    book: BookQuote, *, is_buy: bool, quantity: Decimal
) -> PriceQuote:
    """Price a market order: cross the spread, then pay impact and a taker fee."""
    quantity = q(quantity)
    if quantity <= 0:
        raise ValueError("order quantity must be positive")

    reference = book.ask if is_buy else book.bid
    # Impact is charged on the size that actually fills, not on the size that
    # was asked for. The limit path prices the clamped size for the same
    # reason; computing the two from different bases would make a non-binding
    # limit strictly cheaper than the identical market order, which is a free
    # lunch an agent can take on every single order.
    fillable = _fillable(quantity, reference, book.recent_volume)
    fill_price, impact = _impacted_price(
        book, is_buy=is_buy, quantity=fillable, reference=reference
    )
    if fill_price <= 0:
        # An impact large enough to invert the price is not a trade; floor it
        # at one quantum so downstream accounting never divides by zero.
        fill_price = q(Decimal(1).scaleb(-18))

    return PriceQuote(
        reference_price=reference,
        fill_price=fill_price,
        slippage_bps=impact,
        fillable_quantity=fillable,
        fee=_fee(fill_price, fillable, is_maker=False),
        is_maker=False,
    )


def price_limit_order(
    book: BookQuote, *, is_buy: bool, quantity: Decimal, limit_price: Decimal
) -> PriceQuote | None:
    """Price a limit order, or return ``None`` when the market has not crossed.

    Returning ``None`` rather than a fill is the point of this function: a
    simulator that fills every limit at its requested price is the single most
    common way a paper track record becomes fiction.
    """
    quantity = q(quantity)
    if quantity <= 0:
        raise ValueError("order quantity must be positive")
    limit = q(limit_price)
    if limit <= 0:
        raise ValueError("limit price must be positive")

    reference = book.ask if is_buy else book.bid
    crossed = reference <= limit if is_buy else reference >= limit
    if not crossed:
        return None

    fillable = _fillable(quantity, reference, book.recent_volume)
    if fillable <= 0:
        return None

    # The limit is a bound the fill may not breach. Impact can push the price
    # through it; when it does, only the part that fits inside the limit fills,
    # so the *size* is reduced rather than the price being clamped. Clamping
    # the price while filling the whole size would hand the agent the modeled
    # impact for free -- the single easiest way to fake a track record.
    fillable = _largest_size_within_limit(
        book, is_buy=is_buy, quantity=fillable, reference=reference, limit=limit
    )
    if fillable <= 0:
        return None

    raw_price, impact = _impacted_price(
        book, is_buy=is_buy, quantity=fillable, reference=reference
    )
    # Safety net: quantization must never let a fill land outside the limit.
    fill_price = min(raw_price, limit) if is_buy else max(raw_price, limit)
    if fill_price <= 0:
        return None

    return PriceQuote(
        reference_price=reference,
        fill_price=q(fill_price),
        slippage_bps=impact,
        fillable_quantity=fillable,
        fee=_fee(fill_price, fillable, is_maker=False),
        # A crossing order takes liquidity. ``is_maker=True`` is reserved for
        # the resting-limit path a later task adds.
        is_maker=False,
    )
