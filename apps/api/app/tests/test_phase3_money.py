"""Fixed-precision money primitives shared by every Phase 3 financial path."""
from decimal import Decimal, localcontext

import pytest

from app.v1.money import MONEY_SCALE, add, bps, div, dsqrt, mul, neg, parse_money, q, qs, sub


def test_quantize_is_half_even_at_18dp():
    assert q(Decimal("1.0000000000000000005")) == Decimal("1.000000000000000000")
    assert q(Decimal("1.0000000000000000015")) == Decimal("1.000000000000000002")
    assert q(Decimal("2")).as_tuple().exponent == -MONEY_SCALE


def test_quantize_accepts_int_and_str():
    assert q(3) == Decimal("3.000000000000000000")
    assert q("0.5") == Decimal("0.500000000000000000")


def test_canonical_string_has_no_exponent():
    assert qs(q(Decimal("1E-18"))) == "0.000000000000000001"
    assert qs(q(Decimal("1E+20"))) == "100000000000000000000.000000000000000000"
    assert qs(q(Decimal("-2.5"))) == "-2.500000000000000000"


def test_parse_money_rejects_non_finite_and_exponent():
    for bad in ("nan", "NaN", "inf", "-inf", "Infinity", "1e5", "1E5", "", "  ", "abc"):
        with pytest.raises(ValueError):
            parse_money(bad)


def test_parse_money_accepts_plain_decimal_strings():
    assert parse_money("12.5") == Decimal("12.5")
    assert parse_money("-0.000000000000000001") == Decimal("-1E-18")
    assert parse_money("0") == Decimal("0")


def test_bps_is_exact():
    assert bps(Decimal("1000"), Decimal("5")) == q(Decimal("0.5"))
    assert bps(Decimal("1000"), Decimal("0")) == q(Decimal("0"))
    assert bps(Decimal("-1000"), Decimal("5")) == q(Decimal("-0.5"))


def test_dsqrt_is_deterministic_and_quantized():
    first = dsqrt(Decimal("2"))
    assert first == dsqrt(Decimal("2"))
    assert first.as_tuple().exponent == -MONEY_SCALE
    assert abs(first * first - Decimal(2)) < Decimal("1E-15")


def test_dsqrt_of_zero_and_one_are_exact():
    assert dsqrt(Decimal("0")) == q(Decimal("0"))
    assert dsqrt(Decimal("1")) == q(Decimal("1"))


def test_dsqrt_rejects_negative():
    with pytest.raises(ValueError):
        dsqrt(Decimal("-1"))


# --- floats never enter a financial calculation ---------------------------


def test_q_rejects_a_float():
    """``Decimal(0.1)`` carries the binary artifact 0.1000000000000000055..."""
    with pytest.raises(ValueError):
        q(0.1)
    with pytest.raises(ValueError):
        q(1.0)


def test_dsqrt_rejects_a_float():
    with pytest.raises(ValueError):
        dsqrt(2.0)


def test_neg_rejects_a_float():
    with pytest.raises(ValueError):
        neg(0.1)


def test_arithmetic_helpers_reject_floats():
    for helper in (mul, div, add, sub):
        with pytest.raises(ValueError):
            helper(0.1, Decimal("1"))
        with pytest.raises(ValueError):
            helper(Decimal("1"), 0.1)


# --- determinism under a hostile ambient context --------------------------


def test_helpers_ignore_a_narrowed_ambient_context():
    """The wide working context must cover the arithmetic, not just quantize."""
    a, b = Decimal("101"), Decimal("10000000")
    baseline = q(div(mul(a, Decimal("1.000000000000000001")), b))
    with localcontext() as context:
        context.prec = 15
        narrowed = q(div(mul(a, Decimal("1.000000000000000001")), b))
    assert narrowed == baseline


def test_neg_ignores_a_narrowed_ambient_context():
    """``-value`` rounds to the caller's context; ``neg`` must not."""
    value = Decimal("0.012345678912345678")
    for precision in (15, 16, 50):
        with localcontext() as context:
            context.prec = precision
            assert neg(value) == Decimal("-0.012345678912345678")


def test_bps_ignores_a_narrowed_ambient_context():
    baseline = bps(Decimal("101.000000000000000001"), Decimal("5.361167600887973875"))
    with localcontext() as context:
        context.prec = 15
        narrowed = bps(Decimal("101.000000000000000001"), Decimal("5.361167600887973875"))
    assert narrowed == baseline


# --- Phase 4: q_down --------------------------------------------------------


def test_q_down_truncates_toward_zero_at_18dp():
    from app.v1.money import q_down

    assert q_down(Decimal("0.3333333333333333339")) == Decimal("0.333333333333333333")
    assert format(q_down(Decimal("1")), "f") == "1.000000000000000000"


def test_q_down_never_rounds_up():
    from app.v1.money import q_down

    assert q_down(Decimal("0.9999999999999999999")) == Decimal("0.999999999999999999")


def test_q_down_rejects_floats():
    from app.v1.money import q_down

    with pytest.raises(ValueError):
        q_down(0.1)


def test_q_down_ignores_a_narrowed_ambient_context():
    from app.v1.money import q_down

    value = Decimal("0.012345678912345678901")
    with localcontext() as context:
        context.prec = 15
        assert q_down(value) == Decimal("0.012345678912345678")
