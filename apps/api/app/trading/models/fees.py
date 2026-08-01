"""Fee & accounting persistence (Plan 4): the 20 USDG creation-fee saga, refund
obligations, the append-only accounting ledger, per-agent high-water-mark state,
realization events, fee events, collection attempts, and corrections.

Hard invariants:
- Decimal (``NUMERIC(38,18)``) for every money amount; floats rejected.
- The accounting ledger, fee events, realization events, corrections, and
  collection attempts are **append-only** (compensating entries, never edits).
- Every fee event records the ``ACCOUNTING_RULESET_VERSION`` it was computed
  under, and is unique per (realization, ruleset version).
- A refund obligation is immutable; an unpaid obligation is never described as a
  completed refund.
- ``environment`` CHECK-constrained to ``testnet``/``mainnet`` everywhere.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, CheckConstraint, Column, Index, String, UniqueConstraint
from sqlalchemy import text as sa_text
from sqlmodel import Field, SQLModel

from app.v1.models import decimal_field, utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"

_CREATION_FEE_STEPS = (
    "FEE_INTENT", "USER_AUTHORIZED", "SETTLEMENT_VERIFIED", "RESOURCES_PROVISIONED",
    "CREDENTIAL_REQUESTED", "FEE_FINALIZED", "FAILED", "REFUND_OWED",
)
_CREATION_FEE_STEP_LIST = ", ".join(f"'{s}'" for s in _CREATION_FEE_STEPS)

_FEE_OBLIGATION_STATES = ("ACCRUED_UNPAID", "SETTLED", "WAIVED", "CORRECTED")
_FEE_OBLIGATION_LIST = ", ".join(f"'{s}'" for s in _FEE_OBLIGATION_STATES)


# --------------------------------------------------------------------------- #
# Creation-fee saga (append-only step events)
# --------------------------------------------------------------------------- #
class CreationFeeEvent(SQLModel, table=True):
    __tablename__ = "live_creation_fee_events"
    __table_args__ = (
        UniqueConstraint("fee_intent_id", "step", name="uq_creation_fee_step"),
        # DB-level cross-agent guard (Plan 5 review M2): one payment tx can never
        # be applied twice, so it cannot satisfy two agents even under a race.
        Index(
            "uq_creation_fee_tx",
            "environment", "tx_hash",
            unique=True,
            sqlite_where=sa_text("tx_hash IS NOT NULL"),
            postgresql_where=sa_text("tx_hash IS NOT NULL"),
        ),
        CheckConstraint(_ENV_CHECK, name="ck_creation_fee_environment"),
        CheckConstraint(f"step IN ({_CREATION_FEE_STEP_LIST})", name="ck_creation_fee_step"),
        CheckConstraint("amount_base_units = 20000000", name="ck_creation_fee_amount"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    fee_intent_id: str = Field(index=True)
    environment: str = Field(index=True)
    live_agent_id: Optional[int] = Field(default=None, index=True)
    user_id: int = Field(index=True)
    step: str
    amount_base_units: int = Field(default=20_000_000, sa_column=Column(BigInteger()))
    tx_hash: Optional[str] = Field(default=None)
    detail: Optional[str] = Field(default=None, sa_column=Column(String))
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


class RefundObligation(SQLModel, table=True):
    __tablename__ = "live_refund_obligations"
    __table_args__ = (
        UniqueConstraint("obligation_key", name="uq_refund_obligation_key"),
        CheckConstraint(_ENV_CHECK, name="ck_refund_environment"),
        CheckConstraint(
            "status IN ('REFUND_OWED','REFUNDED','MANUAL_REVIEW')",
            name="ck_refund_status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    obligation_key: str
    environment: str = Field(index=True)
    user_id: int = Field(index=True)
    # Plan 5 blocker 2: a refund obligation references the exact agent + fee event.
    live_agent_id: Optional[int] = Field(default=None, index=True)
    creation_fee_event_id: Optional[int] = Field(default=None, index=True)
    fee_intent_id: Optional[str] = Field(default=None, index=True)
    amount_base_units: int = Field(sa_column=Column(BigInteger(), nullable=False))
    reason: str
    status: str = Field(default="REFUND_OWED", index=True)  # mutable status only
    refund_tx_hash: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


# --------------------------------------------------------------------------- #
# Accounting ledger + HWM + realization + fee events + collection + corrections
# --------------------------------------------------------------------------- #
class FeeLedgerEntry(SQLModel, table=True):
    """Append-only signed accounting entry (deposits, withdrawals, PnL, funding,
    fees, refunds, corrections) — the authoritative per-agent cash-flow ledger."""

    __tablename__ = "live_fee_ledger_entries"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_ledger_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    subaccount_index: int
    entry_type: str = Field(index=True)  # REALIZED_PNL, FUNDING, VENUE_FEE, DEPOSIT, ...
    amount: Decimal = decimal_field()  # signed
    is_external_cash_flow: bool = Field(default=False)
    reconciliation_ref: Optional[str] = Field(default=None)
    accounting_ruleset_version: str
    source_ref: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


class HwmState(SQLModel, table=True):
    """Current per-agent high-water-mark pointer; each change is a new version
    (history preserved append-only via ledger + this version chain)."""

    __tablename__ = "live_hwm_state"
    __table_args__ = (
        UniqueConstraint(
            "live_agent_id", "subaccount_index", "hwm_version",
            name="uq_hwm_version",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_hwm_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    subaccount_index: int
    hwm_version: int
    hwm_value: Decimal = decimal_field()
    cumulative_performance: Decimal = decimal_field()
    accounting_ruleset_version: str
    fee_event_id: Optional[int] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


class RealizationEvent(SQLModel, table=True):
    """A finalized realization: the only input from which a fee is computed."""

    __tablename__ = "live_realization_events"
    __table_args__ = (
        UniqueConstraint("realization_source_id", name="uq_realization_source"),
        UniqueConstraint("canonical_input_hash", name="uq_realization_input_hash"),
        CheckConstraint(_ENV_CHECK, name="ck_realization_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    subaccount_index: int
    realization_source_id: str
    realized_quantity: Decimal = decimal_field()
    position_before: Decimal = decimal_field()
    position_after: Decimal = decimal_field()
    entry_cost_basis: Decimal = decimal_field()
    exit_proceeds: Decimal = decimal_field()
    funding: Decimal = decimal_field()
    venue_fees: Decimal = decimal_field()
    strategy_version: int
    mandate_version: int
    effective_risk_version: int
    reconciliation_ref: str
    accounting_ruleset_version: str
    canonical_input_hash: str
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


class FeeEvent(SQLModel, table=True):
    """A performance-fee computation tied to a realization + ruleset version."""

    __tablename__ = "live_fee_events"
    __table_args__ = (
        UniqueConstraint(
            "realization_event_id", "accounting_ruleset_version",
            name="uq_fee_event_per_realization",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_fee_event_environment"),
        CheckConstraint("performance_fee >= 0", name="ck_fee_event_nonneg"),
        CheckConstraint(
            "obligation_state IN ('ACCRUED_UNPAID','SETTLED','WAIVED','CORRECTED')",
            name="ck_fee_event_obligation",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    subaccount_index: int
    realization_event_id: int = Field(index=True)
    cumulative_performance: Decimal = decimal_field()
    hwm_prev: Decimal = decimal_field()
    hwm_new: Decimal = decimal_field()
    fee_eligible_profit: Decimal = decimal_field()
    performance_fee: Decimal = decimal_field()
    accounting_ruleset_version: str
    obligation_state: str = Field(default="ACCRUED_UNPAID", index=True)  # mutable status
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


class FeeCollectionAttempt(SQLModel, table=True):
    """Append-only record of a (future, approved-mechanism) collection attempt.
    Plan 4 records safety evaluations and deferrals; it performs no real
    collection (no approved mechanism yet -> obligations stay ACCRUED_UNPAID)."""

    __tablename__ = "live_fee_collection_attempts"
    __table_args__ = (
        UniqueConstraint("fee_event_id", "attempt_no", name="uq_collection_attempt"),
        CheckConstraint(_ENV_CHECK, name="ck_collection_environment"),
        CheckConstraint(
            "outcome IN ('DEFERRED_UNSAFE','DEFERRED_NO_MECHANISM','BLOCKED','SETTLED')",
            name="ck_collection_outcome",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    fee_event_id: int = Field(index=True)
    attempt_no: int
    outcome: str
    safety_reason: Optional[str] = Field(default=None)
    mechanism: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)


class FeeCorrection(SQLModel, table=True):
    """Compensating accounting correction (never edits a settled event)."""

    __tablename__ = "live_fee_corrections"
    __table_args__ = (
        CheckConstraint(_ENV_CHECK, name="ck_fee_correction_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    live_agent_id: int = Field(index=True)
    subaccount_index: int
    corrects_fee_event_id: Optional[int] = Field(default=None, index=True)
    correction_amount: Decimal = decimal_field()  # signed
    reason: str
    accounting_ruleset_version: str
    reconciliation_ref: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
