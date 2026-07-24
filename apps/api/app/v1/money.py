"""Fixed-precision decimal primitives for every V1 financial calculation.

Every monetary and quantity value in the V1 domain is stored as
``Numeric(38, 18)`` and transported as a plain decimal string. Floats never
appear, including as intermediates: a float intermediate would make a fill
price, a fee, or a realized PnL depend on binary rounding that the database
column cannot represent.

Intermediate arithmetic runs at ``prec=60`` so that a product of two 38-digit
operands is exact before the single final quantize to 18 decimal places.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_EVEN, localcontext
from typing import Iterator


MONEY_SCALE = 18
_QUANTUM = Decimal(1).scaleb(-MONEY_SCALE)

# Scale used to turn an exact Decimal metric into an int64 SQL ORDER BY key
# (see `decimal_to_rank`). 1e9 gives roughly nine significant decimal digits
# of ordering precision -- ample for ranking, not a replacement for the exact
# Decimal value, which always remains the source of truth.
RANK_SCALE = Decimal(10) ** 9
RANK_MAX = 2**63 - 1
RANK_MIN = -(2**63 - 1)

# A full 38-digit x 38-digit product would need 76 digits to be exact; 60 is
# NOT that. It is wide enough for every magnitude this system can reach: with
# capacity-bounded NAVs (far below 10^23) and 18-decimal quantities, no
# reachable product carries more than ~45 significant digits, so the single
# final quantize to 18 dp is unaffected by the working precision.
_WORK_PRECISION = 60
# Newton's method on Decimal is exact-to-precision; 28 digits is far more than
# the 18 the result is quantized to, so the quantized value is stable.
_SQRT_PRECISION = 28

_REJECTED_CHARACTERS = frozenset("eEnNiI")


def _reject_float(value: object) -> None:
    """A float can never enter a financial path, not even as an intermediate.

    ``Decimal(0.1)`` is ``0.1000000000000000055511151231257827``: the binary
    artifact survives the quantize and lands in the database column. Rejecting
    the type is the only reliable place to stop it.
    """
    if isinstance(value, float):
        raise ValueError("financial values must never be floats")


@contextmanager
def working_context() -> Iterator[None]:
    """Run a block of financial arithmetic at the pinned working precision.

    The ambient ``decimal`` context belongs to the caller and may be anything;
    identical inputs must nevertheless produce identical outputs. Every
    multiplication and division on a financial value therefore happens inside
    this context, not merely the final quantize.
    """
    with localcontext() as context:
        context.prec = _WORK_PRECISION
        yield


def _operand(value: Decimal | int | str) -> Decimal:
    _reject_float(value)
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if not value.is_finite():
        raise ValueError("financial values must be finite")
    return value


def mul(left: Decimal | int | str, right: Decimal | int | str) -> Decimal:
    """Multiply at the pinned working precision. Not quantized: quantize once."""
    left, right = _operand(left), _operand(right)
    with working_context():
        return +(left * right)


def div(left: Decimal | int | str, right: Decimal | int | str) -> Decimal:
    """Divide at the pinned working precision. Not quantized: quantize once."""
    left, right = _operand(left), _operand(right)
    with working_context():
        return +(left / right)


def add(left: Decimal | int | str, right: Decimal | int | str) -> Decimal:
    """Add at the pinned working precision."""
    left, right = _operand(left), _operand(right)
    with working_context():
        return +(left + right)


def sub(left: Decimal | int | str, right: Decimal | int | str) -> Decimal:
    """Subtract at the pinned working precision."""
    left, right = _operand(left), _operand(right)
    with working_context():
        return +(left - right)


def neg(value: Decimal | int | str) -> Decimal:
    """Negate at the pinned working precision.

    ``-value`` is not a substitute: the unary operator rounds to the *ambient*
    context, so a caller running at ``prec=15`` would record a different fee
    than the same call at the default precision.
    """
    value = _operand(value)
    with working_context():
        return -value


def q(value: Decimal | int | str) -> Decimal:
    """Quantize to the storage scale using banker's rounding."""
    _reject_float(value)
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if not value.is_finite():
        raise ValueError("financial values must be finite")
    with working_context():
        return value.quantize(_QUANTUM, rounding=ROUND_HALF_EVEN)


def q_down(value: Decimal | int | str) -> Decimal:
    """Quantize to the storage scale, truncating toward zero.

    Conversions between assets and shares round *in the vault's favor* so that
    rounding can only ever strand dust inside the vault, never mint value an
    investor could extract by cycling deposits and withdrawals.
    """
    _reject_float(value)
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if not value.is_finite():
        raise ValueError("financial values must be finite")
    with working_context():
        return value.quantize(_QUANTUM, rounding=ROUND_DOWN)


def qs(value: Decimal) -> str:
    """Render a canonical decimal string with no exponent notation."""
    return format(q(value), "f")


def parse_money(value: str) -> Decimal:
    """Parse a strict plain decimal string.

    Exponent notation and the non-finite spellings are rejected rather than
    coerced, so a runtime cannot smuggle ``1e400`` or ``nan`` through a field
    that the database column would silently mangle.
    """
    if not isinstance(value, str):
        raise ValueError("financial values must be decimal strings")
    candidate = value.strip()
    if not candidate:
        raise ValueError("financial value is empty")
    if _REJECTED_CHARACTERS & set(candidate):
        raise ValueError("financial values must be plain decimal notation")
    try:
        parsed = Decimal(candidate)
    except InvalidOperation as error:
        raise ValueError("financial value is not a decimal") from error
    if not parsed.is_finite():
        raise ValueError("financial values must be finite")
    return parsed


def decimal_to_rank(value: Decimal | None) -> int | None:
    """Scale an exact Decimal metric into an int64 SQL ``ORDER BY``/``WHERE`` key.

    Multiplies by ``RANK_SCALE`` (1e9) and rounds to the nearest integer
    (banker's rounding), then saturates into ``[RANK_MIN, RANK_MAX]`` --
    ``[-(2**63-1), 2**63-1]`` -- so no reachable Decimal magnitude can ever
    overflow a signed 64-bit column. This is an ordering key only: two
    Decimal values that differ by less than ~1e-9 can map to the same rank
    and therefore compare equal in SQL (ties then resolve via the tie-break
    column, e.g. ``vault_id``). The exact Decimal string remains the value
    every response payload and every other comparison uses; this integer
    exists solely so SQLite/Postgres can ``ORDER BY``/``WHERE`` on it without
    the TEXT-affinity lexicographic-sort problem ``PreciseNumeric`` has on
    SQLite. ``None`` maps to ``None`` (NULL stays NULL).
    """
    if value is None:
        return None
    with working_context():
        scaled = (value * RANK_SCALE).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    if scaled > RANK_MAX:
        return RANK_MAX
    if scaled < RANK_MIN:
        return RANK_MIN
    return int(scaled)


def bps(value: Decimal, basis_points: Decimal) -> Decimal:
    """Return ``value * basis_points / 10000`` at storage precision."""
    return q(div(mul(value, basis_points), Decimal(10000)))


def dln(value: Decimal) -> Decimal:
    """Deterministic natural log, quantized to the storage scale.

    ``Decimal.ln`` is correctly rounded to the active context precision, so
    pinning the precision here makes the result reproducible across platforms
    and Python builds -- unlike ``math.log``, which would reintroduce a float.
    """
    _reject_float(value)
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if not value.is_finite():
        raise ValueError("financial values must be finite")
    if value <= 0:
        raise ValueError("logarithm of a non-positive financial value is undefined")
    with localcontext() as context:
        context.prec = _SQRT_PRECISION
        result = value.ln()
    return q(result)


def dsqrt(value: Decimal) -> Decimal:
    """Deterministic square root, quantized to the storage scale.

    ``Decimal.sqrt`` is correctly rounded to the active context precision, so
    pinning the precision here makes the result reproducible across platforms
    and Python builds -- unlike ``math.sqrt``, which would reintroduce a float.
    """
    _reject_float(value)
    if not isinstance(value, Decimal):
        value = Decimal(value)
    if not value.is_finite():
        raise ValueError("financial values must be finite")
    if value < 0:
        raise ValueError("square root of a negative financial value is undefined")
    with localcontext() as context:
        context.prec = _SQRT_PRECISION
        root = value.sqrt()
    return q(root)
