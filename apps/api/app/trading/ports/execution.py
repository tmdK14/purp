"""Live-only execution port contracts (Plan 1, Task 4).

This module defines the *contract* by which the trading domain hands a
fully-validated order intent to a live venue adapter and receives a result.
There is deliberately **no** default, mock, or simulated implementation:

* :class:`LiveExecutionPort` is a :class:`~typing.Protocol` -- a structural
  interface an adapter must satisfy.
* :func:`require_port` raises :class:`ExecutionUnavailable` when no adapter is
  wired. Callers treat that exception as a *safe-stop* signal (pause / halt);
  they never fall back to simulation.

:class:`OrderIntent` is a frozen, ``slots``-ed dataclass that enforces every
protective invariant at construction time. All money and quantity fields are
:class:`decimal.Decimal`; ``float`` is rejected outright (never silently
coerced) so rounding error can never enter a live order. Only marketable-limit
orders are permitted in V1, ``limit_price`` and ``expires_at`` are mandatory,
and reduce-only / post-position guards prevent an order from flipping or
over-extending a position.

Only stdlib is used and no floating-point values appear anywhere in this module.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from app.trading.domain.states import OrderState

__all__ = [
    "ExecutionUnavailable",
    "ProtectedOrderViolation",
    "OrderIntent",
    "ExecutionResult",
    "LiveExecutionPort",
    "require_port",
]

#: The single order type permitted in V1. Unrestricted ``market``, ``twap``,
#: ``stop``, and every other type are forbidden by policy.
_PERMITTED_ORDER_TYPE = "marketable_limit"

#: Allowed order sides.
_SIDES = frozenset({"buy", "sell"})


class ExecutionUnavailable(Exception):
    """No live execution adapter is available.

    Forward execution must fail safely: callers pause/halt on this signal; they
    never fall back to simulation. Raised by :func:`require_port` when the port
    is ``None``.
    """


class ProtectedOrderViolation(ValueError):
    """An :class:`OrderIntent` violates a protective trading invariant.

    Subclasses :class:`ValueError` because it always signals an invalid intent
    (bad side, forbidden order type, reduce-only reversal, position cap breach).
    """


def _reject_float(name: str, value: object) -> None:
    """Reject ``float`` (or bool) values for a Decimal-only field.

    ``bool`` is a subclass of ``int`` and is not a numeric money type here; we
    reject it too so ``quantity=True`` cannot masquerade as ``1``. The check runs
    *before* any Decimal conversion so a float can never be silently coerced.
    """
    if isinstance(value, float):
        raise TypeError(
            f"{name} must be a decimal.Decimal, not float "
            f"(floats are forbidden for money/quantity fields)"
        )


def _require_decimal(name: str, value: object) -> Decimal:
    """Assert ``value`` is a :class:`~decimal.Decimal`, rejecting ``float``."""
    _reject_float(name, value)
    if not isinstance(value, Decimal):
        raise TypeError(
            f"{name} must be a decimal.Decimal, not {type(value).__name__}"
        )
    return value


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """A fully-specified, self-validating live order intent.

    Every protective invariant is enforced in :meth:`__post_init__`; a
    constructed instance is therefore always safe to hand to a live adapter.
    """

    user_id: str
    agent_id: str
    subaccount_ref: str
    strategy_version: str
    mandate_version: str
    effective_risk_version: str
    market: str
    side: str
    order_type: str
    reduce_only: bool
    quantity: Decimal
    limit_price: Decimal
    slippage_bps: Decimal
    expected_pre_position: Decimal
    max_post_position: Decimal
    expires_at: datetime
    idempotency_key: str
    correlation_id: str
    #: The venue-facing order id allocated at preparation time. It MUST travel
    #: to the signer: the signer otherwise derives its own from a hash of the
    #: correlation id, so the venue records a different id than we stored and
    #: reconciliation -- which matches on exactly this field -- can never link a
    #: local order to its venue counterpart. Optional only so existing callers
    #: and tests keep working; production always supplies it.
    client_order_index: int | None = None

    def __post_init__(self) -> None:
        # --- Decimal-only enforcement (float rejected before any coercion) ---
        _require_decimal("quantity", self.quantity)
        _require_decimal("limit_price", self.limit_price)
        _require_decimal("slippage_bps", self.slippage_bps)
        _require_decimal("expected_pre_position", self.expected_pre_position)
        _require_decimal("max_post_position", self.max_post_position)

        # --- Mandatory limit price / expiry, order type, side ---
        if self.order_type != _PERMITTED_ORDER_TYPE:
            raise ProtectedOrderViolation(
                f"order_type {self.order_type!r} is forbidden; only "
                f"{_PERMITTED_ORDER_TYPE!r} is permitted in V1"
            )

        if self.side not in _SIDES:
            raise ValueError(
                f"side must be one of {sorted(_SIDES)!r}, got {self.side!r}"
            )

        if not isinstance(self.expires_at, datetime):
            raise TypeError("expires_at must be a datetime")
        if self.expires_at.tzinfo is None:
            raise ValueError("expires_at must be timezone-aware (UTC)")

        # --- Numeric bounds ---
        if self.quantity <= 0:
            raise ValueError("quantity must be > 0")
        if self.limit_price <= 0:
            raise ValueError("limit_price must be > 0 (it is mandatory)")
        if self.slippage_bps < 0:
            raise ValueError("slippage_bps must be >= 0")
        if self.max_post_position < 0:
            raise ValueError("max_post_position must be >= 0")

        # --- Non-empty identifiers ---
        if not self.idempotency_key:
            raise ValueError("idempotency_key must be a non-empty string")
        if not self.correlation_id:
            raise ValueError("correlation_id must be a non-empty string")

        # --- Reduce-only reversal guard / post-position cap ---
        signed_qty = self.quantity if self.side == "buy" else -self.quantity
        if self.reduce_only:
            if self.side == "sell":
                if self.expected_pre_position <= 0:
                    raise ProtectedOrderViolation(
                        "REDUCE_ONLY_REVERSAL: sell reduce-only requires a "
                        "positive (long) pre-position"
                    )
                if self.quantity > self.expected_pre_position:
                    raise ProtectedOrderViolation(
                        "REDUCE_ONLY_REVERSAL: sell quantity exceeds the long "
                        "pre-position and would flip through zero"
                    )
            else:  # side == "buy"
                if self.expected_pre_position >= 0:
                    raise ProtectedOrderViolation(
                        "REDUCE_ONLY_REVERSAL: buy reduce-only requires a "
                        "negative (short) pre-position"
                    )
                if self.quantity > -self.expected_pre_position:
                    raise ProtectedOrderViolation(
                        "REDUCE_ONLY_REVERSAL: buy quantity exceeds the short "
                        "pre-position and would flip through zero"
                    )
        else:
            post_position = self.expected_pre_position + signed_qty
            if abs(post_position) > self.max_post_position:
                raise ProtectedOrderViolation(
                    f"POST_POSITION_CAP: post-trade position magnitude "
                    f"{abs(post_position)} exceeds cap {self.max_post_position}"
                )


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Outcome of a submit/cancel against the live venue.

    ``filled_quantity`` and ``average_fill_price`` are Decimal-only; ``raised_at``
    records when the adapter produced this result and must be tz-aware.
    """

    intent: OrderIntent
    state: OrderState
    venue_order_id: str | None
    raised_at: datetime
    filled_quantity: Decimal = field(default_factory=lambda: Decimal("0"))
    average_fill_price: Decimal | None = None

    def __post_init__(self) -> None:
        _require_decimal("filled_quantity", self.filled_quantity)
        if self.filled_quantity < 0:
            raise ValueError("filled_quantity must be >= 0")

        if self.average_fill_price is not None:
            _require_decimal("average_fill_price", self.average_fill_price)
            if self.average_fill_price <= 0:
                raise ValueError(
                    "average_fill_price must be a positive Decimal or None"
                )

        if not isinstance(self.raised_at, datetime):
            raise TypeError("raised_at must be a datetime")
        if self.raised_at.tzinfo is None:
            raise ValueError("raised_at must be timezone-aware (UTC)")


@runtime_checkable
class LiveExecutionPort(Protocol):
    """Structural interface a live venue adapter must satisfy.

    There is no default, mock, or simulated implementation in the domain. An
    adapter is injected at the edge; absence is surfaced via
    :func:`require_port`.
    """

    async def submit(self, intent: OrderIntent) -> ExecutionResult:
        """Submit ``intent`` to the venue and return its result."""
        ...

    async def cancel(
        self,
        *,
        agent_id: str,
        venue_order_id: str,
        correlation_id: str,
    ) -> ExecutionResult:
        """Cancel a live order and return its result."""
        ...


def require_port(port: LiveExecutionPort | None) -> LiveExecutionPort:
    """Return ``port`` or raise :class:`ExecutionUnavailable`.

    There is no default, no mock, and no simulated implementation. Callers treat
    :class:`ExecutionUnavailable` as a safe-stop signal.
    """
    if port is None:
        raise ExecutionUnavailable(
            "no live execution adapter is wired; refusing to simulate -- "
            "caller must safe-stop (pause/halt)"
        )
    return port
