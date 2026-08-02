"""Corrected split-custody signing boundary (Plan 6).

Evidence (docs/live-trading/plan6-lighter-sdk-evidence.md): Lighter orders are
signed by a Lighter-native API key (40-byte keypair, 80-byte signature), NOT by
the Ethereum owner wallet. Privy custodies the Ethereum/L1 owner wallet. The
native SDK/API key can also sign withdrawals, transfers, leverage changes, etc.,
so a closed Python interface is a necessary but NOT sufficient boundary — the
signer process must be isolated and submission must be independently gated.

This module defines four fail-closed ports:

  PrivyOwnerWalletPort   — L1 owner wallet + API-key registration/rotation/revocation
                           + deposits/withdrawals via an explicit management path.
                           NEVER signs routine Lighter orders.
  LighterApiKeyManagerPort — generate/register/rotate/revoke the Lighter-native API
                           key; never exposes the private key.
  LighterOrderSignerPort — signs ONLY the Purp-approved order operation union.
  LighterSubmissionPort  — enforces the transaction-type allowlist and submits.

All default implementations are fail-closed (raise / report unavailable) until the
Robinhood-Lighter venue facts are verified. `PrivyLighterSigner` is DEPRECATED as an
order signer (see app/signer/privy/signer.py).
"""
from __future__ import annotations

from enum import Enum
from typing import Protocol, runtime_checkable


class SignerBoundaryError(Exception):
    """Fail-closed: the requested signing/submission cannot proceed."""


# Blocked readiness reason until Robinhood-Lighter facts are confirmed.
VENUE_FACTS_UNVERIFIED = "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"


class OrderOperation(str, Enum):
    """The ONLY operations the order signer/submission path may ever handle."""

    CREATE_ORDER = "create_order"
    MODIFY_ORDER = "modify_order"  # only if required; still order-scoped
    CANCEL_ORDER = "cancel_order"
    CANCEL_ALL_ORDERS = "cancel_all_orders"


ALLOWED_ORDER_OPERATIONS = frozenset(
    {
        OrderOperation.CREATE_ORDER,
        OrderOperation.MODIFY_ORDER,
        OrderOperation.CANCEL_ORDER,
        OrderOperation.CANCEL_ALL_ORDERS,
    }
)

# Native SDK capabilities that MUST never be reachable through the signer or the
# submission gateway (they exist on the installed SDK — see the evidence package).
DENIED_OPERATIONS = frozenset(
    {
        "withdraw",
        "transfer",
        "transfer_same_master_account",
        "change_api_key",
        "create_api_key",
        "create_sub_account",
        "update_leverage",
        "update_margin",
        "stake_assets",
        "unstake_assets",
        "mint_shares",
        "burn_shares",
        "create_public_pool",
        "update_public_pool",
        "approve_integrator",
        "sign_bytes",
        "generic_sdk_call",
        "arbitrary_transaction",
    }
)


def is_allowed_order_operation(op: object) -> bool:
    """True only for the approved order union; everything else is denied."""
    try:
        return OrderOperation(op) in ALLOWED_ORDER_OPERATIONS
    except (ValueError, TypeError):
        return False


def assert_allowed_operation(op: object) -> OrderOperation:
    """Return the OrderOperation or raise fail-closed for anything outside the union."""
    name = op.value if isinstance(op, OrderOperation) else op
    if isinstance(name, str) and name in DENIED_OPERATIONS:
        raise SignerBoundaryError(f"operation {name!r} is explicitly denied by the signer boundary")
    if not is_allowed_order_operation(op):
        raise SignerBoundaryError(f"operation {op!r} is not in the approved order union")
    return OrderOperation(op)


# --------------------------------------------------------------------------- #
# Ports
# --------------------------------------------------------------------------- #
@runtime_checkable
class PrivyOwnerWalletPort(Protocol):
    """Privy-custodied L1 owner wallet + Lighter-account management. NOT an order signer."""

    def is_available(self) -> bool: ...
    def owner_address(self, *, agent_id: int, environment: str) -> str: ...
    # API-key lifecycle is owner-signed (SignChangePubKey requires the eth key).
    def register_api_key(self, *, agent_id: int, environment: str, public_key: str) -> str: ...
    def rotate_api_key(self, *, agent_id: int, environment: str, new_public_key: str) -> str: ...
    def revoke_api_key(self, *, agent_id: int, environment: str, api_key_index: int) -> str: ...
    # Funds movement is a SEPARATE explicit management path (never routine trading).


@runtime_checkable
class LighterApiKeyManagerPort(Protocol):
    """Manages the Lighter-native API key. Never exposes the private key."""

    def generate_keypair(self) -> tuple[str, str]: ...  # -> (public_key, fingerprint); private stays in signer secret store
    def registration_status(self, *, agent_id: int, environment: str) -> str: ...
    def rotate(self, *, agent_id: int, environment: str) -> str: ...
    def revoke(self, *, agent_id: int, environment: str) -> str: ...


@runtime_checkable
class LighterOrderSignerPort(Protocol):
    """Signs ONLY the approved order union. No withdraw/transfer/apikey/generic-sign."""

    def is_ready(self) -> bool: ...
    def readiness_reason(self) -> str | None: ...
    def sign(self, *, operation: OrderOperation, payload: dict) -> dict: ...


@runtime_checkable
class LighterSubmissionPort(Protocol):
    """Validates the signed tx type against the allowlist, then submits."""

    def is_ready(self) -> bool: ...
    def submit(self, *, operation: OrderOperation, signed_tx: dict) -> dict: ...


# --------------------------------------------------------------------------- #
# Fail-closed default implementations (used until venue facts are verified)
# --------------------------------------------------------------------------- #
class UnavailableOwnerWallet:
    def is_available(self) -> bool:
        return False

    def _fail(self, *_a, **_k):
        raise SignerBoundaryError("Privy owner wallet unavailable (fail closed)")

    owner_address = register_api_key = rotate_api_key = revoke_api_key = _fail  # type: ignore[assignment]


class UnavailableApiKeyManager:
    def generate_keypair(self) -> tuple[str, str]:
        raise SignerBoundaryError("Lighter API-key manager unavailable (fail closed)")

    def registration_status(self, *, agent_id: int, environment: str) -> str:
        return "UNREGISTERED"

    def rotate(self, *, agent_id: int, environment: str) -> str:
        raise SignerBoundaryError("Lighter API-key manager unavailable (fail closed)")

    def revoke(self, *, agent_id: int, environment: str) -> str:
        raise SignerBoundaryError("Lighter API-key manager unavailable (fail closed)")


class FailClosedOrderSigner:
    """Default order signer: not ready until Robinhood-Lighter facts are verified."""

    def __init__(self, reason: str = VENUE_FACTS_UNVERIFIED) -> None:
        self._reason = reason

    def is_ready(self) -> bool:
        return False

    def readiness_reason(self) -> str | None:
        return self._reason

    def sign(self, *, operation: OrderOperation, payload: dict) -> dict:
        assert_allowed_operation(operation)  # deny non-order ops even when unavailable
        raise SignerBoundaryError(f"order signer not ready: {self._reason}")


class SubmissionDisabled:
    """Default submission gateway: hard-disabled + type-allowlist enforced."""

    def __init__(self, reason: str = "PURP_LIGHTER_SUBMISSION_ENABLED=false") -> None:
        self._reason = reason

    def is_ready(self) -> bool:
        return False

    def submit(self, *, operation: OrderOperation, signed_tx: dict) -> dict:
        assert_allowed_operation(operation)  # reject withdrawal/transfer/etc. even if wired
        raise SignerBoundaryError(f"lighter submission disabled: {self._reason}")


__all__ = [
    "SignerBoundaryError",
    "VENUE_FACTS_UNVERIFIED",
    "OrderOperation",
    "ALLOWED_ORDER_OPERATIONS",
    "DENIED_OPERATIONS",
    "is_allowed_order_operation",
    "assert_allowed_operation",
    "PrivyOwnerWalletPort",
    "LighterApiKeyManagerPort",
    "LighterOrderSignerPort",
    "LighterSubmissionPort",
    "UnavailableOwnerWallet",
    "UnavailableApiKeyManager",
    "FailClosedOrderSigner",
    "SubmissionDisabled",
]
