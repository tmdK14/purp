"""USDG funding persistence (Plan 4): verified-contract registry, deposit
intents, observed chain transactions, deposit reconciliation, and
withdrawal-readiness / withdrawal intents.

Hard invariants:
- Decimal (``NUMERIC(38,18)``) for every human money amount; exact chain base
  units are stored as bounded integers (``BigInteger``); floats rejected.
- No private keys or wallet signatures are stored — only transaction references
  (hashes/addresses) needed to verify settlement.
- The verified-contract registry is the fail-closed source of truth for
  deposit-intent construction: a deposit intent may only be built from a
  ``VERIFIED`` registry entry. Mainnet and testnet entries are independent.
- ``environment`` is CHECK-constrained to ``testnet``/``mainnet`` on every table.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy import text as sa_text
from sqlmodel import Field, SQLModel

from app.v1.models import decimal_field, optional_decimal_field, utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"

_REGISTRY_STATES = ("UNVERIFIED", "VERIFIED", "REVOKED", "SUPERSEDED")
_REGISTRY_STATE_LIST = ", ".join(f"'{s}'" for s in _REGISTRY_STATES)

_DEPOSIT_STATES = (
    "CREATED", "AWAITING_WALLET", "USER_SIGNED", "SUBMITTED", "CHAIN_CONFIRMED",
    "LIGHTER_PENDING", "SETTLED", "FAILED", "EXPIRED", "REORGED", "MANUAL_REVIEW",
)
_DEPOSIT_STATE_LIST = ", ".join(f"'{s}'" for s in _DEPOSIT_STATES)


def _base_units_column(nullable: bool = False):
    """Exact on-chain base units (bounded integer, never a float or Decimal)."""
    return Field(default=None if nullable else 0, sa_column=Column(BigInteger(), nullable=nullable))


# --------------------------------------------------------------------------- #
# Verified-contract registry — fail-closed source of truth
# --------------------------------------------------------------------------- #
class VerifiedContractRegistry(SQLModel, table=True):
    """One verified funding-contract set per (environment, chain_id, version).

    Deposit-intent construction reads only ``status='VERIFIED'`` rows whose
    fields are internally consistent. Testnet entries stay ``UNVERIFIED`` until
    the testnet-deposit boundary is externally resolved.
    """

    __tablename__ = "live_contract_registry"
    __table_args__ = (
        UniqueConstraint("environment", "registry_version", name="uq_registry_version"),
        # At most one VERIFIED entry per (environment, chain_id, token_address);
        # UNVERIFIED/SUPERSEDED/REVOKED history may coexist.
        Index(
            "uq_registry_verified",
            "environment", "chain_id", "token_address",
            unique=True,
            sqlite_where=sa_text("status='VERIFIED'"),
            postgresql_where=sa_text("status='VERIFIED'"),
        ),
        CheckConstraint(_ENV_CHECK, name="ck_registry_environment"),
        CheckConstraint(f"status IN ({_REGISTRY_STATE_LIST})", name="ck_registry_status"),
        CheckConstraint("token_decimals >= 0 AND token_decimals <= 36", name="ck_registry_decimals"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    registry_version: int
    chain_id: int
    rpc_identifier: str
    token_symbol: str
    token_address: str
    token_decimals: int
    zklighter_address: str
    deposit_method: str
    deposit_selector: str
    contract_code_hash: str
    discovery_source: str
    evidence_hash: str
    status: str = Field(index=True)
    verified_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Deposit intents (append-only unsigned intents)
# --------------------------------------------------------------------------- #
class DepositIntent(SQLModel, table=True):
    __tablename__ = "live_deposit_intents"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_deposit_idempotency"),
        UniqueConstraint(
            "live_agent_id", "subaccount_index", "intent_nonce",
            name="uq_deposit_intent_nonce",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_deposit_environment"),
        CheckConstraint(f"state IN ({_DEPOSIT_STATE_LIST})", name="ck_deposit_state"),
        CheckConstraint("amount_base_units > 0", name="ck_deposit_amount_positive"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    idempotency_key: str
    live_agent_id: int = Field(index=True)
    user_id: int = Field(index=True)
    subaccount_index: int
    environment: str = Field(index=True)
    intent_nonce: str
    registry_version: int  # binds the exact verified-contract set used
    chain_id: int
    user_wallet: str
    token_address: str
    token_decimals: int
    amount_base_units: int = _base_units_column()
    amount: Decimal = decimal_field()  # human-readable, for display only
    spender: str  # ZkLighter (approve spender)
    destination_contract: str  # ZkLighter (deposit target)
    recipient_account_index: int
    method_selector: str
    calldata_hash: str
    expires_at: datetime
    # Mutable lifecycle:
    state: str = Field(default="CREATED", index=True)
    tx_hash: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Observed chain transactions
# --------------------------------------------------------------------------- #
class ChainTransaction(SQLModel, table=True):
    __tablename__ = "live_chain_transactions"
    __table_args__ = (
        UniqueConstraint("environment", "tx_hash", name="uq_chain_tx_per_env"),
        CheckConstraint(_ENV_CHECK, name="ck_chain_tx_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    chain_id: int
    tx_hash: str = Field(index=True)
    deposit_intent_id: Optional[int] = Field(default=None, index=True)
    sender: Optional[str] = Field(default=None)
    to_address: Optional[str] = Field(default=None)
    decoded_method: Optional[str] = Field(default=None)
    decoded_amount_base_units: Optional[int] = _base_units_column(nullable=True)
    success: Optional[bool] = Field(default=None)
    confirmations: int = Field(default=0)
    finality_satisfied: bool = Field(default=False)
    reorged: bool = Field(default=False)
    observed_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Deposit reconciliation (chain <-> Lighter match, append-only fact)
# --------------------------------------------------------------------------- #
class DepositReconciliation(SQLModel, table=True):
    __tablename__ = "live_deposit_reconciliations"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_deposit_recon_environment"),
        CheckConstraint(
            "outcome IN ('CLEAN','MISMATCH','EXTERNAL_FUNDING','PENDING')",
            name="ck_deposit_recon_outcome",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: Optional[int] = Field(default=None, index=True)
    subaccount_index: int
    deposit_intent_id: Optional[int] = Field(default=None, index=True)
    chain_transaction_id: Optional[int] = Field(default=None, index=True)
    lighter_collateral_delta_base_units: Optional[int] = _base_units_column(nullable=True)
    outcome: str
    reconciliation_ref: str
    detail: Optional[str] = Field(default=None, sa_column=Column(String))
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Withdrawal readiness (per-condition snapshot, append-only fact)
# --------------------------------------------------------------------------- #
class WithdrawalReadinessCheck(SQLModel, table=True):
    __tablename__ = "live_withdrawal_readiness_checks"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_withdrawal_readiness_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    subaccount_index: int
    ready: bool = Field(default=False)
    condition_code: str  # e.g. AGENT_HALTED, POSITION_FLAT, NO_UNKNOWN_ORDERS ...
    current_value: Optional[str] = Field(default=None)
    required_value: Optional[str] = Field(default=None)
    evidence_ref: Optional[str] = Field(default=None)
    checked_at: datetime = Field(default_factory=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Withdrawal intents (user-signed, own-L1-address only)
# --------------------------------------------------------------------------- #
class WithdrawalIntent(SQLModel, table=True):
    __tablename__ = "live_withdrawal_intents"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_withdrawal_idempotency"),
        CheckConstraint(_ENV_CHECK, name="ck_withdrawal_environment"),
        CheckConstraint("amount_base_units > 0", name="ck_withdrawal_amount_positive"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    idempotency_key: str
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    user_id: int = Field(index=True)
    subaccount_index: int
    destination_l1_address: str  # MUST equal the account's own L1 address
    token_address: str
    amount_base_units: int = _base_units_column()
    amount: Decimal = decimal_field()
    readiness_evidence_ref: Optional[str] = Field(default=None)
    state: str = Field(default="CREATED")
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)
