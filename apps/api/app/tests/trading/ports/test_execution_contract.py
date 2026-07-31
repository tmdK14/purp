"""Contract tests for the live-only execution port (Plan 1, Task 4).

Every protective invariant on :class:`OrderIntent` / :class:`ExecutionResult`
and the safe-stop behaviour of :func:`require_port` is exercised here. Money and
quantity fields are Decimal-only; ``float`` must be rejected rather than coerced.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.trading.domain.states import OrderState
from app.trading.ports.execution import (
    ExecutionResult,
    ExecutionUnavailable,
    LiveExecutionPort,
    OrderIntent,
    ProtectedOrderViolation,
    require_port,
)

_FUTURE = datetime(2030, 1, 1, tzinfo=timezone.utc)
_NAIVE = datetime(2030, 1, 1)


def _intent(**overrides: object) -> OrderIntent:
    """Build a valid :class:`OrderIntent`, applying any field overrides.

    Baseline: a non-reduce-only buy of 1 with pre-position 0 and a generous cap.
    """
    params: dict[str, object] = {
        "user_id": "u1",
        "agent_id": "a1",
        "subaccount_ref": "sub-1",
        "strategy_version": "sv1",
        "mandate_version": "mv1",
        "effective_risk_version": "rv1",
        "market": "ETH-PERP",
        "side": "buy",
        "order_type": "marketable_limit",
        "reduce_only": False,
        "quantity": Decimal("1"),
        "limit_price": Decimal("100"),
        "slippage_bps": Decimal("5"),
        "expected_pre_position": Decimal("0"),
        "max_post_position": Decimal("10"),
        "expires_at": _FUTURE,
        "idempotency_key": "idem-1",
        "correlation_id": "corr-1",
    }
    params.update(overrides)
    return OrderIntent(**params)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_valid_intent_constructs() -> None:
    intent = _intent()
    assert intent.order_type == "marketable_limit"
    assert intent.limit_price == Decimal("100")


# --------------------------------------------------------------------------- #
# Rule 2: limit_price / expires_at are mandatory (the plan's protection test)
# --------------------------------------------------------------------------- #
def test_limit_price_none_rejected() -> None:
    with pytest.raises(TypeError):
        _intent(limit_price=None)


def test_expires_at_none_rejected() -> None:
    with pytest.raises((TypeError, ValueError)):
        _intent(expires_at=None)


def test_naive_expires_at_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _intent(expires_at=_NAIVE)


# --------------------------------------------------------------------------- #
# Rule 1: Decimal-only; float rejected for every money/quantity field
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "field_name",
    [
        "quantity",
        "limit_price",
        "slippage_bps",
        "expected_pre_position",
        "max_post_position",
    ],
)
def test_float_rejected_for_decimal_fields(field_name: str) -> None:
    with pytest.raises(TypeError):
        _intent(**{field_name: 1.5})


@pytest.mark.parametrize(
    "field_name",
    [
        "quantity",
        "limit_price",
        "slippage_bps",
        "expected_pre_position",
        "max_post_position",
    ],
)
def test_non_decimal_int_rejected_for_decimal_fields(field_name: str) -> None:
    # int is not Decimal; explicit isinstance check rejects it (no coercion).
    with pytest.raises(TypeError):
        _intent(**{field_name: 1})


# --------------------------------------------------------------------------- #
# Rule 3: only marketable_limit permitted
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "order_type", ["market", "twap", "stop", "limit", ""]
)
def test_forbidden_order_types(order_type: str) -> None:
    with pytest.raises(ProtectedOrderViolation):
        _intent(order_type=order_type)


# --------------------------------------------------------------------------- #
# Rule 4: numeric bounds
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad_quantity", [Decimal("0"), Decimal("-1")])
def test_non_positive_quantity_rejected(bad_quantity: Decimal) -> None:
    with pytest.raises(ValueError, match="quantity"):
        _intent(quantity=bad_quantity)


@pytest.mark.parametrize("bad_price", [Decimal("0"), Decimal("-1")])
def test_non_positive_limit_price_rejected(bad_price: Decimal) -> None:
    with pytest.raises(ValueError, match="limit_price"):
        _intent(limit_price=bad_price)


def test_negative_slippage_rejected() -> None:
    with pytest.raises(ValueError, match="slippage_bps"):
        _intent(slippage_bps=Decimal("-1"))


def test_negative_max_post_position_rejected() -> None:
    with pytest.raises(ValueError, match="max_post_position"):
        _intent(max_post_position=Decimal("-1"))


# --------------------------------------------------------------------------- #
# Rule 5: side membership
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("side", ["long", "short", "BUY", ""])
def test_invalid_side_rejected(side: str) -> None:
    with pytest.raises(ValueError, match="side"):
        _intent(side=side)


# --------------------------------------------------------------------------- #
# Rule 8: non-empty identifiers
# --------------------------------------------------------------------------- #
def test_empty_idempotency_key_rejected() -> None:
    with pytest.raises(ValueError, match="idempotency_key"):
        _intent(idempotency_key="")


def test_empty_correlation_id_rejected() -> None:
    with pytest.raises(ValueError, match="correlation_id"):
        _intent(correlation_id="")


# --------------------------------------------------------------------------- #
# Rule 6: reduce-only reversal guard
# --------------------------------------------------------------------------- #
def test_reduce_only_sell_against_long_at_full_ok() -> None:
    intent = _intent(
        side="sell",
        reduce_only=True,
        quantity=Decimal("5"),
        expected_pre_position=Decimal("5"),
    )
    assert intent.reduce_only is True


def test_reduce_only_sell_quantity_exceeds_long_rejected() -> None:
    with pytest.raises(ProtectedOrderViolation, match="REDUCE_ONLY_REVERSAL"):
        _intent(
            side="sell",
            reduce_only=True,
            quantity=Decimal("6"),
            expected_pre_position=Decimal("5"),
        )


@pytest.mark.parametrize("pre", [Decimal("0"), Decimal("-3")])
def test_reduce_only_sell_non_positive_pre_rejected(pre: Decimal) -> None:
    with pytest.raises(ProtectedOrderViolation, match="REDUCE_ONLY_REVERSAL"):
        _intent(
            side="sell",
            reduce_only=True,
            quantity=Decimal("1"),
            expected_pre_position=pre,
        )


def test_reduce_only_buy_against_short_ok() -> None:
    intent = _intent(
        side="buy",
        reduce_only=True,
        quantity=Decimal("4"),
        expected_pre_position=Decimal("-4"),
    )
    assert intent.reduce_only is True


def test_reduce_only_buy_against_long_rejected() -> None:
    with pytest.raises(ProtectedOrderViolation, match="REDUCE_ONLY_REVERSAL"):
        _intent(
            side="buy",
            reduce_only=True,
            quantity=Decimal("1"),
            expected_pre_position=Decimal("4"),
        )


# --------------------------------------------------------------------------- #
# Rule 7: post-position cap (non-reduce-only)
# --------------------------------------------------------------------------- #
def test_post_position_cap_breach_rejected() -> None:
    with pytest.raises(ProtectedOrderViolation, match="POST_POSITION_CAP"):
        _intent(
            side="buy",
            quantity=Decimal("5"),
            expected_pre_position=Decimal("9"),
            max_post_position=Decimal("10"),
        )


def test_post_position_cap_within_bounds_ok() -> None:
    intent = _intent(
        side="buy",
        quantity=Decimal("1"),
        expected_pre_position=Decimal("9"),
        max_post_position=Decimal("10"),
    )
    assert intent.max_post_position == Decimal("10")


def test_post_position_cap_short_side_ok() -> None:
    # Selling into a short: pre -9, sell 1 -> -10, cap 10 (abs) ok.
    intent = _intent(
        side="sell",
        quantity=Decimal("1"),
        expected_pre_position=Decimal("-9"),
        max_post_position=Decimal("10"),
    )
    assert intent.side == "sell"


# --------------------------------------------------------------------------- #
# Frozen-ness
# --------------------------------------------------------------------------- #
def test_intent_is_frozen() -> None:
    intent = _intent()
    with pytest.raises(dataclasses.FrozenInstanceError):
        intent.quantity = Decimal("2")  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# ExecutionResult
# --------------------------------------------------------------------------- #
def _result(**overrides: object) -> ExecutionResult:
    params: dict[str, object] = {
        "intent": _intent(),
        "state": OrderState.SUBMITTED,
        "venue_order_id": "v-1",
        "raised_at": _FUTURE,
    }
    params.update(overrides)
    return ExecutionResult(**params)  # type: ignore[arg-type]


def test_execution_result_defaults() -> None:
    result = _result()
    assert result.filled_quantity == Decimal("0")
    assert result.average_fill_price is None


def test_execution_result_float_filled_quantity_rejected() -> None:
    with pytest.raises(TypeError):
        _result(filled_quantity=1.0)


def test_execution_result_negative_filled_quantity_rejected() -> None:
    with pytest.raises(ValueError, match="filled_quantity"):
        _result(filled_quantity=Decimal("-1"))


def test_execution_result_float_average_price_rejected() -> None:
    with pytest.raises(TypeError):
        _result(average_fill_price=100.0)


@pytest.mark.parametrize("bad_price", [Decimal("0"), Decimal("-1")])
def test_execution_result_non_positive_average_price_rejected(
    bad_price: Decimal,
) -> None:
    with pytest.raises(ValueError, match="average_fill_price"):
        _result(average_fill_price=bad_price)


def test_execution_result_naive_raised_at_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _result(raised_at=_NAIVE)


def test_execution_result_is_frozen() -> None:
    result = _result()
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.venue_order_id = "other"  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# require_port safe-stop
# --------------------------------------------------------------------------- #
def test_require_port_none_raises_execution_unavailable() -> None:
    with pytest.raises(ExecutionUnavailable):
        require_port(None)


def test_require_port_returns_provided_port() -> None:
    class _Adapter:
        async def submit(self, intent: OrderIntent) -> ExecutionResult:
            raise NotImplementedError

        async def cancel(
            self, *, agent_id: str, venue_order_id: str, correlation_id: str
        ) -> ExecutionResult:
            raise NotImplementedError

    adapter = _Adapter()
    assert require_port(adapter) is adapter
    assert isinstance(adapter, LiveExecutionPort)


def test_reduce_only_flag_defaults_expiry_in_future_unused() -> None:
    # Freshness (expiry in the future) is checked at submission, not here:
    # a past-but-tz-aware expiry still constructs.
    past = datetime.now(timezone.utc) - timedelta(days=1)
    intent = _intent(expires_at=past)
    assert intent.expires_at == past
