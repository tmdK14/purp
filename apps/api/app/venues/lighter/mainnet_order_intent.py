"""Non-submitting mainnet order-intent adapter (Plan 7, Phase 3D).

Serializes and validates the EXACT Lighter mainnet order intent (market
precision, minimum size, quantity, price, order type, time-in-force,
reduce-only) and returns a sanitized prepared-order preview. It is
deliberately, structurally NON-SUBMITTING:

  * it never signs (no key, no signature construction);
  * it never submits (no network, no `send_tx`/submit method exists);
  * there is no method on this class that can reach the venue submit endpoint.

Numeric quantities are Decimal-only (floats are rejected by the shared
precision core). The signing-domain chain id (466324) is recorded on the
preview for provenance but is never used to sign anything here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal

from . import mainnet_facts as facts
from .precision import (
    BelowVenueMinimum,
    enforce_minimums,
    price_to_ticks,
    quantize_buy_limit,
    quantize_sell_limit,
    quantize_size_down,
    size_to_ticks,
)
from .types import MarketMeta

_MARKET = "MARKET"


class OrderIntentInvalid(ValueError):
    """The requested order intent is not serializable for this venue/market."""


@dataclass(frozen=True, slots=True)
class OrderIntent:
    market_id: int
    symbol: str
    is_ask: bool  # True = sell/ask, False = buy/bid
    order_type: str  # a key of mainnet_facts.ORDER_TYPES
    time_in_force: str  # a key of mainnet_facts.TIME_IN_FORCE
    base_amount: Decimal
    price: Decimal  # ignored/0 for MARKET
    reduce_only: bool
    client_order_index: int


@dataclass(frozen=True, slots=True)
class PreparedOrderPreview:
    environment: str
    submission_disabled: bool
    signing_domain_chain_id: int
    market_id: int
    symbol: str
    side: str  # "ask" | "bid"
    order_type: str
    order_type_code: int
    time_in_force: str
    time_in_force_code: int
    reduce_only: bool
    base_amount: str
    price: str
    base_ticks: int
    price_ticks: int
    client_order_index: int

    def as_dict(self) -> dict:
        return asdict(self)


class MainnetOrderIntentBuilder:
    """Validate + serialize an order intent into a sanitized preview. No submit."""

    def build_preview(self, *, intent: OrderIntent, meta: MarketMeta) -> PreparedOrderPreview:
        if intent.market_id != meta.market_id:
            raise OrderIntentInvalid(
                f"intent market_id {intent.market_id} != meta market_id {meta.market_id}"
            )
        if intent.order_type not in facts.ORDER_TYPES:
            raise OrderIntentInvalid(f"unsupported order_type {intent.order_type!r}")
        if intent.time_in_force not in facts.TIME_IN_FORCE:
            raise OrderIntentInvalid(f"unsupported time_in_force {intent.time_in_force!r}")
        if intent.reduce_only and not facts.REDUCE_ONLY_SUPPORTED:
            raise OrderIntentInvalid("reduce_only not supported on this venue")
        if intent.client_order_index < 0:
            raise OrderIntentInvalid("client_order_index must be >= 0")

        is_market = intent.order_type == _MARKET

        # Quantize size DOWN to the market step; reject a zero result.
        size = quantize_size_down(intent.base_amount, meta)  # rejects float
        if size <= 0:
            raise OrderIntentInvalid("base_amount quantizes to zero at this precision")

        if is_market:
            price = Decimal(0)
            price_ticks = 0
            # Only the base floor is enforceable without a reference price.
            if size < meta.min_base_amount:
                raise BelowVenueMinimum(
                    f"size {size} below min_base_amount {meta.min_base_amount}"
                )
        else:
            if intent.price <= 0:
                raise OrderIntentInvalid("limit price must be > 0")
            price = (quantize_sell_limit if intent.is_ask else quantize_buy_limit)(
                intent.price, meta
            )
            # Enforces both the base floor and the notional (min_quote) floor.
            enforce_minimums(size, price, meta)
            price_ticks = price_to_ticks(price, meta)

        return PreparedOrderPreview(
            environment="PRODUCTION",
            submission_disabled=True,
            signing_domain_chain_id=facts.SIGNING_DOMAIN_CHAIN_ID,
            market_id=meta.market_id,
            symbol=meta.symbol,
            side="ask" if intent.is_ask else "bid",
            order_type=intent.order_type,
            order_type_code=facts.ORDER_TYPES[intent.order_type],
            time_in_force=intent.time_in_force,
            time_in_force_code=facts.TIME_IN_FORCE[intent.time_in_force],
            reduce_only=bool(intent.reduce_only),
            base_amount=str(size),
            price=str(price),
            base_ticks=size_to_ticks(size, meta),
            price_ticks=price_ticks,
            client_order_index=intent.client_order_index,
        )


__all__ = [
    "MainnetOrderIntentBuilder", "OrderIntent", "PreparedOrderPreview",
    "OrderIntentInvalid",
]
