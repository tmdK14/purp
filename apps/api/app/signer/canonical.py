"""Canonical, deterministic order/cancel payloads and their hash (Plan 2).

These are the exact, protected representations that the ``OrderPreparationGateway``
produces and a future signer consumes. They are:

- **protected**: an order payload can only be LIMIT + IOC with a positive
  explicit price and size; MARKET / GTT / POST_ONLY are rejected at
  construction (contract §4). Unrestricted market orders can never be built.
- **deterministic**: :func:`canonical_hash` serializes fields in a fixed order
  with canonical value formatting, so the hash is field-order-independent and
  reproducible across processes (no Python hash randomization).
- **secret-free**: the payloads carry venue *indices* and a nonce, never a
  private key, token, or mnemonic. Signing material lives only behind the
  Plan 3 signer.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields

# Lighter constants (contract §4/§5). Only these two are permitted in V1.
ORDER_TYPE_LIMIT = 0
ORDER_TIME_IN_FORCE_IOC = 0

_UINT48_MAX = (1 << 48) - 1


class ProtectedOrderViolation(ValueError):
    """Raised when a payload would violate the protected-order policy."""


@dataclass(frozen=True, slots=True)
class CanonicalOrderPayload:
    """A fully-specified, protected marketable-limit order awaiting signing.

    All amounts are integer venue *ticks* (already precision-quantized); the
    Decimal→ticks conversion happens upstream in the precision layer.
    """

    market_id: int
    client_order_index: int
    base_amount_ticks: int
    price_ticks: int
    is_ask: bool
    order_type: int
    time_in_force: int
    reduce_only: bool
    order_expiry_ms: int
    account_index: int
    api_key_index: int
    nonce: int
    integrator_account_index: int
    integrator_taker_fee: int
    integrator_maker_fee: int
    correlation_id: str

    def __post_init__(self) -> None:
        if self.order_type != ORDER_TYPE_LIMIT:
            raise ProtectedOrderViolation(
                f"order_type must be LIMIT ({ORDER_TYPE_LIMIT}); "
                f"got {self.order_type}. Market/stop/twap orders are forbidden in V1."
            )
        if self.time_in_force != ORDER_TIME_IN_FORCE_IOC:
            raise ProtectedOrderViolation(
                f"time_in_force must be IOC ({ORDER_TIME_IN_FORCE_IOC}); "
                f"got {self.time_in_force}. GTT/POST_ONLY are forbidden in V1."
            )
        if self.base_amount_ticks <= 0:
            raise ValueError("base_amount_ticks must be positive")
        if self.price_ticks <= 0:
            raise ValueError("price_ticks must be positive (explicit limit required)")
        if not (0 < self.client_order_index <= _UINT48_MAX):
            raise ValueError(
                f"client_order_index must be a positive uint48 (1..{_UINT48_MAX})"
            )
        if self.order_expiry_ms <= 0:
            raise ValueError("order_expiry_ms must be a positive venue-valid value")
        if self.account_index < 0 or self.api_key_index < 0 or self.nonce < 0:
            raise ValueError("account_index, api_key_index, nonce must be non-negative")
        if not self.correlation_id:
            raise ValueError("correlation_id is required")


@dataclass(frozen=True, slots=True)
class CanonicalCancelPayload:
    """A cancel of one venue order by its indices."""

    market_id: int
    order_index: int
    client_order_index: int
    account_index: int
    api_key_index: int
    nonce: int
    correlation_id: str

    def __post_init__(self) -> None:
        if not (0 < self.client_order_index <= _UINT48_MAX):
            raise ValueError("client_order_index must be a positive uint48")
        if self.account_index < 0 or self.api_key_index < 0 or self.nonce < 0:
            raise ValueError("account_index, api_key_index, nonce must be non-negative")
        if not self.correlation_id:
            raise ValueError("correlation_id is required")


def _canonical_dict(payload: object) -> dict:
    # Sorted keys + separators give a byte-stable serialization independent of
    # field declaration order and of the interpreter's hash seed.
    return {f.name: getattr(payload, f.name) for f in fields(payload)}


def canonical_hash(payload: CanonicalOrderPayload | CanonicalCancelPayload) -> str:
    """Return the SHA-256 hex digest of the canonical serialization."""
    body = json.dumps(
        _canonical_dict(payload),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()
