"""Privy trading-wallet policy (Plan 6).

Two separate authorization surfaces:
- the high-frequency TRADING authorization key may only sign the smallest venue
  operation set (Lighter order create/modify/cancel), capped and allowlisted;
- MANAGEMENT operations (create wallet, rotate policy) use a DIFFERENT key and
  are never permitted to the trading key.

The trading policy DENIES everything that could move or expose funds.
"""
from __future__ import annotations

from dataclasses import dataclass, field

ALLOWED_OPERATIONS: frozenset[str] = frozenset(
    {"lighter_order_create", "lighter_order_modify", "lighter_order_cancel"}
)
DENIED_OPERATIONS: frozenset[str] = frozenset(
    {
        "wallet_export",
        "transfer",
        "withdrawal",
        "arbitrary_contract_call",
        "ownership_change",
        "policy_change",
        "add_unrestricted_signer",
        "mainnet_from_testnet",
    }
)


@dataclass(frozen=True)
class TradingWalletPolicy:
    """Server-side cap for one trading wallet. Enforced by Privy policy AND by
    the mandate/effective-risk layer; this object is the source rendered into a
    Privy policy document."""

    environment: str  # 'testnet' | 'mainnet'
    market_allowlist: frozenset[int]
    max_notional_ticks: int
    max_leverage: int
    max_orders_per_minute: int
    allowed_operations: frozenset[str] = field(default_factory=lambda: ALLOWED_OPERATIONS)

    def __post_init__(self) -> None:
        if self.environment not in {"testnet", "mainnet"}:
            raise ValueError("environment must be testnet|mainnet")
        if not self.allowed_operations <= ALLOWED_OPERATIONS:
            raise ValueError("trading policy may only allow the venue operation set")
        if self.allowed_operations & DENIED_OPERATIONS:
            raise ValueError("trading policy must never allow a denied operation")
        if self.max_notional_ticks <= 0 or self.max_leverage <= 0 or self.max_orders_per_minute <= 0:
            raise ValueError("caps must be positive")

    def permits(self, operation: str, *, market_id: int, environment: str) -> bool:
        if environment != self.environment:  # testnet policy never authorizes mainnet
            return False
        if operation in DENIED_OPERATIONS or operation not in self.allowed_operations:
            return False
        return market_id in self.market_allowlist


@dataclass(frozen=True)
class ManagementPolicy:
    """Wallet management (create/rotate). MUST NOT reuse the trading key."""

    trading_authorization_key_id: str
    management_authorization_key_id: str

    def __post_init__(self) -> None:
        if self.trading_authorization_key_id == self.management_authorization_key_id:
            raise ValueError("management ops must not use the trading authorization key")
