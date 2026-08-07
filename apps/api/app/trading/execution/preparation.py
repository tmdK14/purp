"""OrderPreparationGateway (Plan 2).

Validates and serializes an approved order into a canonical signer payload and
persists the immutable ``OrderIntent`` plus its operational ``VenueOrder`` at
``POLICY_APPROVED``. It performs every protected-order and precision check, but
it **never signs and never submits** — the production dependency graph stops
here. Signing (``SIGNED``) and transmission (``SUBMITTED``) belong to the
Plan 3 signer and the ``VenueSubmissionGateway`` respectively.

The two guarantees that make this safe:

* the canonical payload can only be LIMIT + IOC with an explicit positive price
  (``CanonicalOrderPayload`` rejects anything else), and
* the quantized size/price never loosen the caller's price bound or exceed an
  approved notional/quantity cap (``precision`` rounds protectively and
  ``check_within_caps`` enforces the mandate ceiling).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlmodel import Session

from app.signer.canonical import CanonicalOrderPayload, canonical_hash
from app.trading.domain.states import OrderState, assert_order_transition
from app.trading.execution.client_order_index import allocate_client_order_index
from app.trading.models.execution import OrderIntent, VenueOrder
from app.trading.ports.execution import OrderIntent as ProtectedOrderIntent
from app.venues.lighter.precision import (
    check_within_caps,
    enforce_minimums,
    price_to_ticks,
    quantize_buy_limit,
    quantize_sell_limit,
    quantize_size_down,
    size_to_ticks,
)
from app.venues.lighter.types import MarketMeta

# Lighter wire constants (contract §4/§5): LIMIT order, IOC time-in-force.
_ORDER_TYPE_LIMIT = 0
_TIF_IOC = 0

_DECIMAL_FIELDS = (
    "quantity", "limit_price", "slippage_bps",
    "expected_pre_position", "max_post_position", "max_notional",
)


@dataclass(frozen=True, slots=True)
class OrderPreparationRequest:
    live_agent_id: int
    venue_account_index: int
    api_key_index: int
    strategy_version_id: int
    mandate_version_id: int
    effective_risk_authorization_id: int
    market: str
    market_id: int
    side: str  # 'buy' | 'sell'
    reduce_only: bool
    quantity: Decimal
    limit_price: Decimal
    slippage_bps: Decimal
    expected_pre_position: Decimal
    max_post_position: Decimal
    max_notional: Decimal
    order_expiry_ms: int
    nonce: int
    environment: str
    idempotency_key: str
    correlation_id: str
    integrator_account_index: int = 0
    integrator_taker_fee: int = 0
    integrator_maker_fee: int = 0

    def __post_init__(self) -> None:
        for name in _DECIMAL_FIELDS:
            value = getattr(self, name)
            if isinstance(value, float):
                raise TypeError(
                    f"{name} must be a decimal.Decimal, not float "
                    f"(floats are forbidden for money/quantity fields)"
                )
            if not isinstance(value, Decimal):
                raise TypeError(f"{name} must be a decimal.Decimal")
        if self.side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")


@dataclass(frozen=True, slots=True)
class PreparedOrder:
    order_intent_id: int
    venue_order_id: int
    canonical_payload: CanonicalOrderPayload
    payload_hash: str


class OrderPreparationGateway:
    """Turns an approved order into a persisted, signable canonical payload."""

    def prepare(
        self,
        session: Session,
        request: OrderPreparationRequest,
        *,
        market_meta: MarketMeta,
        lease: "FencedLease | None" = None,
        now: "datetime | None" = None,
    ) -> PreparedOrder:
        # Plan 3 fencing: when a per-agent lease is supplied, validate it before
        # allocating the client_order_index and before persisting, so a stale
        # worker cannot prepare an order after losing its lease. The isolated
        # signer independently re-reads and re-validates the fencing generation
        # (including a pre-send compare-and-set) as the authoritative check.
        if lease is not None:
            from app.trading.coordination.agent_lock import validate as _validate_lease

            _validate_lease(session, lease, now or datetime.now(timezone.utc))
        is_ask = request.side == "sell"

        # 1) Protected-order validation (marketable_limit, reduce-only reversal,
        #    post-position cap, Decimal, mandatory limit + expiry). Reuses the
        #    Plan 1 frozen contract so the rules live in exactly one place.
        expires_at = datetime.fromtimestamp(
            request.order_expiry_ms / 1000, tz=timezone.utc
        )
        ProtectedOrderIntent(
            user_id="",
            agent_id=str(request.live_agent_id),
            subaccount_ref=str(request.venue_account_index),
            strategy_version=str(request.strategy_version_id),
            mandate_version=str(request.mandate_version_id),
            effective_risk_version=str(request.effective_risk_authorization_id),
            market=request.market,
            side=request.side,
            order_type="marketable_limit",
            reduce_only=request.reduce_only,
            quantity=request.quantity,
            limit_price=request.limit_price,
            slippage_bps=request.slippage_bps,
            expected_pre_position=request.expected_pre_position,
            max_post_position=request.max_post_position,
            expires_at=expires_at,
            idempotency_key=request.idempotency_key,
            correlation_id=request.correlation_id,
        )

        # 2) Precision: quantize protectively, enforce minimums and the mandate
        #    notional cap, then convert to integer venue ticks.
        price = (
            quantize_sell_limit(request.limit_price, market_meta)
            if is_ask
            else quantize_buy_limit(request.limit_price, market_meta)
        )
        size = quantize_size_down(request.quantity, market_meta)
        enforce_minimums(size, price, market_meta)
        check_within_caps(
            size, price, max_quantity=request.quantity, max_notional=request.max_notional
        )
        base_ticks = size_to_ticks(size, market_meta)
        price_ticks = price_to_ticks(price, market_meta)

        # 3) Allocate the deterministic client_order_index (caller holds the lock).
        client_order_index = allocate_client_order_index(
            session, venue_account_index=request.venue_account_index
        )

        # 4) Persist the immutable intent (records the quantized, actually-sent
        #    quantity/price) and its operational venue order.
        intent = OrderIntent(
            live_agent_id=request.live_agent_id,
            venue_account_index=request.venue_account_index,
            strategy_version_id=request.strategy_version_id,
            mandate_version_id=request.mandate_version_id,
            effective_risk_authorization_id=request.effective_risk_authorization_id,
            market=request.market,
            market_id=request.market_id,
            side=request.side,
            order_type="marketable_limit",
            reduce_only=request.reduce_only,
            quantity=size,
            limit_price=price,
            slippage_bps=request.slippage_bps,
            expected_pre_position=request.expected_pre_position,
            max_post_position=request.max_post_position,
            client_order_index=client_order_index,
            order_expiry_ms=request.order_expiry_ms,
            idempotency_key=request.idempotency_key,
            correlation_id=request.correlation_id,
            environment=request.environment,
        )
        session.add(intent)
        session.flush()

        # 5) Build the canonical payload, then create the venue order directly at
        #    POLICY_APPROVED with its payload hash set at insert. Preparation is
        #    atomic (validate -> approve): INTENT_CREATED -> POLICY_APPROVED is a
        #    legal transition (asserted below), and payload_hash is a set-once
        #    field, so it is written at construction rather than mutated after.
        payload = CanonicalOrderPayload(
            market_id=request.market_id,
            client_order_index=client_order_index,
            base_amount_ticks=base_ticks,
            price_ticks=price_ticks,
            is_ask=is_ask,
            order_type=_ORDER_TYPE_LIMIT,
            time_in_force=_TIF_IOC,
            reduce_only=request.reduce_only,
            order_expiry_ms=request.order_expiry_ms,
            account_index=request.venue_account_index,
            api_key_index=request.api_key_index,
            nonce=request.nonce,
            integrator_account_index=request.integrator_account_index,
            integrator_taker_fee=request.integrator_taker_fee,
            integrator_maker_fee=request.integrator_maker_fee,
            correlation_id=request.correlation_id,
        )
        digest = canonical_hash(payload)
        assert_order_transition(
            OrderState.INTENT_CREATED, OrderState.POLICY_APPROVED
        )
        order = VenueOrder(
            order_intent_id=intent.id,
            live_agent_id=request.live_agent_id,
            venue_account_index=request.venue_account_index,
            client_order_index=client_order_index,
            state=OrderState.POLICY_APPROVED.value,
            payload_hash=digest,
        )
        session.add(order)
        session.flush()

        return PreparedOrder(
            order_intent_id=intent.id,
            venue_order_id=order.id,
            canonical_payload=payload,
            payload_hash=digest,
        )
