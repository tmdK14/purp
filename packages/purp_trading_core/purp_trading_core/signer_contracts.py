"""Closed signer request/decision contracts (Plan 3, transaction allowlist).

The signer accepts a **closed discriminated union** of exactly three request
types and nothing else. There is no generic "operation" string, no raw venue
message type, and no free-form payload. Because the union is closed and each
member is a frozen dataclass with a fixed field set, funds-removal,
balance-movement, credential-rotation, sub-account provisioning,
leverage/margin adjustment, and share issuance/redemption operations are
**structurally unrepresentable**: there is no class to construct and
:func:`parse_signer_request` rejects any ``kind`` outside the allowlist and any
field outside the target dataclass.

The signer's *output*, :class:`SignerDecision`, is likewise sanitized: it has no
field capable of carrying a signed blob, private key, data-encryption key, read
token, or raw SDK response. The signed message is broadcast internally and
never returned to the caller.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields
from datetime import datetime
from decimal import Decimal
from typing import ClassVar, Mapping, Union

from .canonical import (
    ORDER_TIME_IN_FORCE_IOC,
    ORDER_TYPE_LIMIT,
    CanonicalCancelPayload,
    CanonicalOrderPayload,
)
from .codes import RejectionCode

_UINT48_MAX = (1 << 48) - 1

_ENVIRONMENTS = frozenset({"testnet", "mainnet"})
_EXECUTION_MODES = frozenset({"normal", "emergency"})

# Attribute names that must NEVER appear on a request or a decision. Kept here
# as a single source of truth for the release-gate source scan and the
# defensive assertions below.
_FORBIDDEN_ATTRS = frozenset(
    {"private_key", "tx_info", "signed_tx", "dek", "read_token", "sdk_response", "raw"}
)


class UnsupportedSignerOperation(ValueError):
    """Raised when a payload names a ``kind`` outside the closed allowlist."""


class UnknownSignerField(ValueError):
    """Raised when a payload carries a field the target request cannot hold."""


def _reject_float(name: str, value: object) -> None:
    if isinstance(value, float):
        raise TypeError(
            f"{name} must be a Decimal, not float; floats are rejected to avoid "
            "binary rounding in money/size fields"
        )


def _require_aware(name: str, value: datetime) -> None:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError(f"{name} must be timezone-aware")


def _decimal_to_ticks(name: str, value: Decimal) -> int:
    """Convert an integral Decimal tick count to int (lossless only)."""
    if value != value.to_integral_value():
        raise ValueError(
            f"{name}={value} is not an integral tick count; precision "
            "quantization must occur upstream"
        )
    return int(value)


@dataclass(frozen=True, slots=True)
class CreateLimitIocOrderRequest:
    """The ONLY order this signer can be asked to sign: LIMIT + IOC.

    There is intentionally no ``order_type`` or ``time_in_force`` field to set;
    LIMIT + IOC is implicit and fixed. Market, stop, TWAP, GTT, and POST-ONLY
    orders cannot be expressed by this type.
    """

    kind: ClassVar[str] = "create_limit_ioc_order"

    request_id: str
    correlation_id: str
    issued_at: datetime
    expires_at: datetime
    agent_id: str
    subaccount_index: int
    environment: str
    policy_version: int
    mandate_version: int
    effective_risk_version: int
    fencing_generation: int
    market: str
    market_id: int
    is_ask: bool
    reduce_only: bool
    quantity: Decimal
    limit_price: Decimal
    order_expiry_ms: int
    expected_pre_position: Decimal
    max_post_position: Decimal
    execution_mode: str
    slippage_ceiling_bps: Decimal
    client_order_index: int
    nonce: int
    api_key_index: int

    def __post_init__(self) -> None:
        if not self.request_id:
            raise ValueError("request_id is required")
        if not self.correlation_id:
            raise ValueError("correlation_id is required")
        if self.environment not in _ENVIRONMENTS:
            raise ValueError(
                f"environment must be one of {sorted(_ENVIRONMENTS)}; "
                f"got {self.environment!r}"
            )
        if self.execution_mode not in _EXECUTION_MODES:
            raise ValueError(
                f"execution_mode must be one of {sorted(_EXECUTION_MODES)}; "
                f"got {self.execution_mode!r}"
            )
        for name in (
            "quantity",
            "limit_price",
            "expected_pre_position",
            "max_post_position",
            "slippage_ceiling_bps",
        ):
            _reject_float(name, getattr(self, name))
        _require_aware("issued_at", self.issued_at)
        _require_aware("expires_at", self.expires_at)
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be strictly after issued_at")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.limit_price <= 0:
            raise ValueError("limit_price must be positive (explicit limit required)")
        if self.slippage_ceiling_bps < 0:
            raise ValueError("slippage_ceiling_bps must be non-negative")
        if not (0 < self.client_order_index <= _UINT48_MAX):
            raise ValueError(
                f"client_order_index must be a positive uint48 (1..{_UINT48_MAX})"
            )
        if self.order_expiry_ms <= 0:
            raise ValueError("order_expiry_ms must be positive")
        if self.subaccount_index < 0 or self.api_key_index < 0 or self.nonce < 0:
            raise ValueError(
                "subaccount_index, api_key_index, nonce must be non-negative"
            )

    def to_canonical_order(self) -> CanonicalOrderPayload:
        """Project to the protected canonical payload with LIMIT + IOC fixed."""
        return CanonicalOrderPayload(
            market_id=self.market_id,
            client_order_index=self.client_order_index,
            base_amount_ticks=_decimal_to_ticks("quantity", self.quantity),
            price_ticks=_decimal_to_ticks("limit_price", self.limit_price),
            is_ask=self.is_ask,
            order_type=ORDER_TYPE_LIMIT,
            time_in_force=ORDER_TIME_IN_FORCE_IOC,
            reduce_only=self.reduce_only,
            order_expiry_ms=self.order_expiry_ms,
            account_index=self.subaccount_index,
            api_key_index=self.api_key_index,
            nonce=self.nonce,
            integrator_account_index=0,
            integrator_taker_fee=0,
            integrator_maker_fee=0,
            correlation_id=self.correlation_id,
        )


@dataclass(frozen=True, slots=True)
class CancelOrderRequest:
    """Cancel a single resting order by its venue indices."""

    kind: ClassVar[str] = "cancel_order"

    request_id: str
    correlation_id: str
    issued_at: datetime
    expires_at: datetime
    agent_id: str
    subaccount_index: int
    environment: str
    policy_version: int
    fencing_generation: int
    market_id: int
    order_index: int
    client_order_index: int
    nonce: int
    api_key_index: int

    def __post_init__(self) -> None:
        if not self.request_id:
            raise ValueError("request_id is required")
        if not self.correlation_id:
            raise ValueError("correlation_id is required")
        if self.environment not in _ENVIRONMENTS:
            raise ValueError(
                f"environment must be one of {sorted(_ENVIRONMENTS)}; "
                f"got {self.environment!r}"
            )
        _require_aware("issued_at", self.issued_at)
        _require_aware("expires_at", self.expires_at)
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be strictly after issued_at")
        if not (0 < self.client_order_index <= _UINT48_MAX):
            raise ValueError("client_order_index must be a positive uint48")
        if self.subaccount_index < 0 or self.api_key_index < 0 or self.nonce < 0:
            raise ValueError(
                "subaccount_index, api_key_index, nonce must be non-negative"
            )

    def to_canonical_cancel(self) -> CanonicalCancelPayload:
        return CanonicalCancelPayload(
            market_id=self.market_id,
            order_index=self.order_index,
            client_order_index=self.client_order_index,
            account_index=self.subaccount_index,
            api_key_index=self.api_key_index,
            nonce=self.nonce,
            correlation_id=self.correlation_id,
        )


@dataclass(frozen=True, slots=True)
class CancelAllOrdersRequest:
    """Cancel all resting orders in one market, or every market when ``None``."""

    kind: ClassVar[str] = "cancel_all_orders"

    request_id: str
    correlation_id: str
    issued_at: datetime
    expires_at: datetime
    agent_id: str
    subaccount_index: int
    environment: str
    policy_version: int
    fencing_generation: int
    market_id: int | None
    nonce: int
    api_key_index: int

    def __post_init__(self) -> None:
        if not self.request_id:
            raise ValueError("request_id is required")
        if not self.correlation_id:
            raise ValueError("correlation_id is required")
        if self.environment not in _ENVIRONMENTS:
            raise ValueError(
                f"environment must be one of {sorted(_ENVIRONMENTS)}; "
                f"got {self.environment!r}"
            )
        _require_aware("issued_at", self.issued_at)
        _require_aware("expires_at", self.expires_at)
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at must be strictly after issued_at")
        if self.subaccount_index < 0 or self.api_key_index < 0 or self.nonce < 0:
            raise ValueError(
                "subaccount_index, api_key_index, nonce must be non-negative"
            )


SignerRequest = Union[
    CreateLimitIocOrderRequest, CancelOrderRequest, CancelAllOrdersRequest
]

# The closed allowlist. Any kind not a key here is structurally unsupported.
_KIND_MAP: dict[str, type] = {
    CreateLimitIocOrderRequest.kind: CreateLimitIocOrderRequest,
    CancelOrderRequest.kind: CancelOrderRequest,
    CancelAllOrdersRequest.kind: CancelAllOrdersRequest,
}


def parse_signer_request(payload: Mapping) -> SignerRequest:
    """Build a request from an untrusted mapping through the closed allowlist.

    Rejects any ``kind`` outside :data:`_KIND_MAP` and any field the target
    dataclass does not declare. There is no code path that accepts a raw venue
    transaction type or a generic operation.
    """
    if "kind" not in payload:
        raise UnsupportedSignerOperation("payload is missing the 'kind' discriminant")
    kind = payload["kind"]
    cls = _KIND_MAP.get(kind)
    if cls is None:
        raise UnsupportedSignerOperation(
            f"operation {kind!r} is not in the signer allowlist "
            f"{sorted(_KIND_MAP)}"
        )
    allowed = {f.name for f in fields(cls)}
    provided = set(payload) - {"kind"}
    unknown = provided - allowed
    if unknown:
        raise UnknownSignerField(
            f"{cls.__name__} does not accept fields {sorted(unknown)}"
        )
    kwargs = {k: v for k, v in payload.items() if k != "kind"}
    return cls(**kwargs)


def signer_request_hash(req: SignerRequest) -> str:
    """Canonical SHA-256 of a request: field-order-independent, replayable-safe.

    Replay is detectable through the (request_id, nonce, fencing_generation)
    fields, all of which participate in the digest.
    """
    body = {f.name: getattr(req, f.name) for f in fields(req)}
    body["kind"] = req.kind
    serialized = json.dumps(
        body, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class SignerDecision:
    """Sanitized signer outcome — NEVER carries signing material or a signed tx.

    The signed transaction is broadcast internally by the signer; only a venue
    transaction hash (an already-public identifier) can leave. This dataclass
    has no field for a signed tx, private key, DEK, read token, or SDK response.
    """

    request_id: str
    decision: str  # 'SIGNED' | 'REJECTED'
    reject_code: str | None
    venue_tx_hash: str | None
    client_order_index: int | None
    acknowledgement_state: str | None
    policy_version: int
    ruleset_version: str
    audit_ref: str

    def __post_init__(self) -> None:
        if self.decision not in {"SIGNED", "REJECTED"}:
            raise ValueError("decision must be 'SIGNED' or 'REJECTED'")
        if self.decision == "REJECTED":
            if not self.reject_code:
                raise ValueError("a REJECTED decision must carry a reject_code")
            if self.venue_tx_hash is not None:
                raise ValueError("a REJECTED decision must not carry a venue_tx_hash")
        if self.reject_code is not None and self.reject_code not in set(RejectionCode):
            raise ValueError(f"reject_code {self.reject_code!r} is not a RejectionCode")
        if not self.audit_ref:
            raise ValueError("audit_ref is required")
        # Defensive: forbidden signing material must be structurally absent.
        for name in _FORBIDDEN_ATTRS:
            if hasattr(self, name):
                raise AssertionError(
                    f"SignerDecision must never expose {name!r}"
                )
