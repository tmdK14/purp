"""The deterministic V1 liquidity, slippage and fee model."""
from decimal import Decimal, localcontext

import pytest

from app.v1.execution.model import (
    MAKER_FEE_BPS,
    MAX_MODEL_SLIPPAGE_BPS,
    SYNTHETIC_SPREAD_BPS,
    TAKER_FEE_BPS,
    BookQuote,
    price_limit_order,
    price_market_order,
    slippage_bps,
    synthesize_book,
)
from app.v1.money import q


DEEP = Decimal("10000000")

# Limits so far outside the book that they constrain nothing: the order is
# economically a market order and must be priced as one.
NON_BINDING_BUY = Decimal("1000000")
NON_BINDING_SELL = Decimal("0.000000000000000001")


def book(bid="99", ask="101", mark="100", volume=DEEP) -> BookQuote:
    return BookQuote(
        bid=q(Decimal(bid)), ask=q(Decimal(ask)), mark=q(Decimal(mark)),
        recent_volume=q(Decimal(volume)), synthetic=False,
    )


# --- book synthesis -------------------------------------------------------


def test_real_top_of_book_is_used_when_present():
    result = synthesize_book(
        mark=Decimal("100"), bid=Decimal("99"), ask=Decimal("101"), recent_volume=DEEP
    )
    assert result.bid == q(Decimal("99"))
    assert result.ask == q(Decimal("101"))
    assert result.synthetic is False


def test_missing_top_of_book_is_synthesized_around_mark():
    result = synthesize_book(mark=Decimal("100"), bid=None, ask=None, recent_volume=DEEP)
    half = q(Decimal("100") * SYNTHETIC_SPREAD_BPS / Decimal(20000))
    assert result.ask == q(Decimal("100") + half)
    assert result.bid == q(Decimal("100") - half)
    assert result.synthetic is True


def test_partial_top_of_book_is_treated_as_missing():
    """A one-sided book cannot price both directions honestly."""
    result = synthesize_book(mark=Decimal("100"), bid=Decimal("99"), ask=None, recent_volume=DEEP)
    assert result.synthetic is True


def test_synthesized_book_rejects_a_non_positive_mark():
    with pytest.raises(ValueError):
        synthesize_book(mark=Decimal("0"), bid=None, ask=None, recent_volume=DEEP)


# --- slippage -------------------------------------------------------------


def test_slippage_rises_with_order_size():
    small = slippage_bps(Decimal("100"), DEEP)
    large = slippage_bps(Decimal("100000"), DEEP)
    assert large > small


def test_slippage_caps_at_the_model_maximum():
    assert slippage_bps(Decimal("1000000"), Decimal("1")) == MAX_MODEL_SLIPPAGE_BPS


def test_zero_volume_market_is_fully_illiquid():
    assert slippage_bps(Decimal("1"), Decimal("0")) == MAX_MODEL_SLIPPAGE_BPS


def test_slippage_is_deterministic():
    first = slippage_bps(Decimal("12345.6789"), Decimal("987654.321"))
    assert first == slippage_bps(Decimal("12345.6789"), Decimal("987654.321"))


def test_slippage_is_independent_of_the_ambient_decimal_context():
    """Determinism must not depend on whatever precision the caller set."""
    expected = Decimal("5.361167600887973875")
    assert slippage_bps(Decimal("101"), Decimal("10000000")) == expected
    with localcontext() as context:
        context.prec = 15
        assert slippage_bps(Decimal("101"), Decimal("10000000")) == expected
    with localcontext() as context:
        context.prec = 50
        assert slippage_bps(Decimal("101"), Decimal("10000000")) == expected


def test_market_quote_is_independent_of_the_ambient_decimal_context():
    baseline = price_market_order(book(), is_buy=True, quantity=Decimal("7.5"))
    with localcontext() as context:
        context.prec = 15
        assert price_market_order(book(), is_buy=True, quantity=Decimal("7.5")) == baseline


def test_limit_quote_is_independent_of_the_ambient_decimal_context():
    """The limit path converts a size to whole quanta, which reads the context.

    The quantity carries a full 18 decimal places and the limit sits exactly
    at the price that size fetches, so the search runs right on its boundary:
    a size rounded by even one quantum lands on the other side of the limit
    and changes the fill. That is the only place a narrowed caller context can
    still be seen from outside.
    """
    quantity = Decimal("12.34567890123456789")
    limit_price = price_market_order(book(), is_buy=True, quantity=quantity).fill_price

    def compute():
        return price_limit_order(
            book(), is_buy=True, quantity=quantity, limit_price=limit_price
        )

    baseline = compute()
    assert baseline is not None
    assert baseline.fillable_quantity == q(quantity)
    for precision in (15, 16, 50):
        with localcontext() as context:
            context.prec = precision
            assert compute() == baseline


# --- market orders --------------------------------------------------------


def test_buy_starts_from_ask_and_adds_slippage():
    quote = price_market_order(book(), is_buy=True, quantity=Decimal("1"))
    assert quote.reference_price == q(Decimal("101"))
    assert quote.fill_price > q(Decimal("101"))
    assert quote.is_maker is False


def test_sell_starts_from_bid_and_subtracts_slippage():
    quote = price_market_order(book(), is_buy=False, quantity=Decimal("1"))
    assert quote.reference_price == q(Decimal("99"))
    assert quote.fill_price < q(Decimal("99"))


def test_fee_is_taker_and_additive_not_netted_into_price():
    quote = price_market_order(book(), is_buy=True, quantity=Decimal("1"))
    expected = q(quote.fill_price * quote.fillable_quantity * TAKER_FEE_BPS / Decimal(10000))
    assert quote.fee == expected
    assert quote.fee > 0


def test_market_order_larger_than_the_window_fills_partially():
    thin = book(volume=Decimal("1000"))
    quote = price_market_order(thin, is_buy=True, quantity=Decimal("100"))
    assert quote.fillable_quantity < q(Decimal("100"))
    assert quote.fillable_quantity > 0


def test_market_order_rejects_a_non_positive_quantity():
    with pytest.raises(ValueError):
        price_market_order(book(), is_buy=True, quantity=Decimal("0"))


# --- limit orders ---------------------------------------------------------


def test_limit_buy_that_does_not_cross_does_not_fill():
    assert price_limit_order(
        book(), is_buy=True, quantity=Decimal("1"), limit_price=Decimal("90")
    ) is None


def test_limit_sell_that_does_not_cross_does_not_fill():
    assert price_limit_order(
        book(), is_buy=False, quantity=Decimal("1"), limit_price=Decimal("110")
    ) is None


def test_crossing_limit_buy_fills_at_the_better_of_book_and_limit():
    """A limit is a price ceiling, not the price every order magically gets."""
    quote = price_limit_order(
        book(), is_buy=True, quantity=Decimal("1"), limit_price=Decimal("105")
    )
    assert quote is not None
    assert quote.fill_price <= q(Decimal("105"))
    assert quote.fill_price >= q(Decimal("101"))
    # A marketable limit takes liquidity from the book, so it is never a maker.
    assert quote.is_maker is False


def test_crossing_limit_never_fills_worse_than_the_limit():
    thin = book(volume=Decimal("500"))
    quote = price_limit_order(
        thin, is_buy=True, quantity=Decimal("100"), limit_price=Decimal("101.5")
    )
    # Guarding the assertion on ``quote is not None`` would let a regression
    # that returns None pass silently, so assert the quote exists first.
    assert quote is not None
    assert quote.fill_price <= q(Decimal("101.5"))


def test_crossing_limit_order_pays_the_taker_fee():
    """Any order that crosses at submission takes liquidity, so it pays taker.

    ``is_maker=True`` is reserved for the resting-limit path a later task adds;
    charging a crossing limit the maker fee is a permanent free lunch against
    the equivalent market order.
    """
    quote = price_limit_order(
        book(), is_buy=True, quantity=Decimal("1"), limit_price=Decimal("105")
    )
    assert quote is not None
    assert quote.is_maker is False
    expected = q(quote.fill_price * quote.fillable_quantity * TAKER_FEE_BPS / Decimal(10000))
    assert quote.fee == expected
    assert MAKER_FEE_BPS < TAKER_FEE_BPS


def test_a_crossing_limit_costs_no_less_than_the_equivalent_market_order():
    """Priced on a book thin enough that the requested size cannot all fill.

    The previous spelling used the default deep book, where nothing clamps and
    both paths therefore priced the same size -- so it passed vacuously and
    could not see the asymmetry it was written to catch.
    """
    thin = book(volume=Decimal("500"))
    limit = price_limit_order(
        thin, is_buy=True, quantity=Decimal("100"), limit_price=NON_BINDING_BUY
    )
    market = price_market_order(thin, is_buy=True, quantity=Decimal("100"))
    assert limit is not None
    assert limit.fill_price == market.fill_price
    assert limit.slippage_bps == market.slippage_bps
    assert limit.fillable_quantity == market.fillable_quantity
    assert limit.fee == market.fee


@pytest.mark.parametrize("is_buy", [True, False])
@pytest.mark.parametrize("quantity", ["0.001", "1", "100", "5000"])
@pytest.mark.parametrize("volume", ["500", "1000", "25000", DEEP])
def test_a_non_binding_limit_is_priced_exactly_like_a_market_order(volume, quantity, is_buy):
    """A limit that constrains nothing must not be cheaper than a market order.

    If the two paths compute impact from different sizes, attaching a nonsense
    limit to what is economically a market order buys the agent free execution
    -- a strictly dominant order type, and exactly the flattery this model
    exists to prevent. Field-for-field equality is the only spelling that
    cannot be satisfied by an asymmetry that merely happens to be small.
    """
    subject = book(volume=Decimal(volume))
    limit = price_limit_order(
        subject,
        is_buy=is_buy,
        quantity=Decimal(quantity),
        limit_price=NON_BINDING_BUY if is_buy else NON_BINDING_SELL,
    )
    market = price_market_order(subject, is_buy=is_buy, quantity=Decimal(quantity))
    assert limit is not None
    assert limit == market


# --- limit clamping reduces size, it does not gift impact -----------------


def test_limit_clamping_reduces_size_rather_than_gifting_impact():
    """The limit bounds the price; the model pays for that in size, not price."""
    thin = book(volume=Decimal("500"))
    unbounded = price_market_order(thin, is_buy=True, quantity=Decimal("100"))
    quote = price_limit_order(
        thin, is_buy=True, quantity=Decimal("100"), limit_price=Decimal("101.5")
    )
    assert quote is not None
    assert quote.fill_price <= q(Decimal("101.5"))
    assert quote.fillable_quantity < unbounded.fillable_quantity
    assert quote.fillable_quantity > 0
    # The slippage charged is the slippage the reduced size actually causes.
    assert quote.slippage_bps == slippage_bps(
        q(quote.reference_price * quote.fillable_quantity), thin.recent_volume
    )


def test_limit_clamping_is_reproducible():
    thin = book(volume=Decimal("500"))
    first = price_limit_order(
        thin, is_buy=True, quantity=Decimal("100"), limit_price=Decimal("101.5")
    )
    second = price_limit_order(
        thin, is_buy=True, quantity=Decimal("100"), limit_price=Decimal("101.5")
    )
    assert first == second


def test_limit_at_the_reference_cannot_absorb_base_impact_and_does_not_fill():
    """Base impact alone breaches a limit set exactly at the ask."""
    assert price_limit_order(
        book(), is_buy=True, quantity=Decimal("1"), limit_price=Decimal("101")
    ) is None


def test_limit_sell_clamping_reduces_size_too():
    thin = book(volume=Decimal("500"))
    quote = price_limit_order(
        thin, is_buy=False, quantity=Decimal("100"), limit_price=Decimal("98.5")
    )
    assert quote is not None
    assert quote.fill_price >= q(Decimal("98.5"))
    assert quote.fillable_quantity > 0


# --- determinism ----------------------------------------------------------


def test_identical_inputs_produce_identical_quotes():
    first = price_market_order(book(), is_buy=True, quantity=Decimal("7.5"))
    second = price_market_order(book(), is_buy=True, quantity=Decimal("7.5"))
    assert first == second


def test_every_quote_field_is_quantized_to_storage_scale():
    quote = price_market_order(book(), is_buy=True, quantity=Decimal("3"))
    for value in (quote.reference_price, quote.fill_price, quote.fee, quote.fillable_quantity):
        assert value.as_tuple().exponent == -18
