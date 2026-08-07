"""The deterministic pre-trade impact-estimation model.

Fill synthesis (price_market_order/price_limit_order) was deleted with
forward simulation in live-trading Plan 1; only book synthesis and
slippage estimation remain, exercised here.
"""
from decimal import Decimal, localcontext

import pytest

from app.v1.execution.model import (
    MAX_MODEL_SLIPPAGE_BPS,
    SYNTHETIC_SPREAD_BPS,
    BookQuote,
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
