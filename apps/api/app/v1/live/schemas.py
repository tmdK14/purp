"""Projection schemas for the ``/v1/live`` surface (Plan 5).

Explicit API projections — never ORM models. Every monetary/quantity field is a
canonical decimal string (``app.v1.money.qs``); timestamps are authoritative;
immutable version references are included where relevant. These projections omit
internal fencing tokens, wrapped-credential references, provider secrets, raw
venue payloads, and KMS/signer internals by construction.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# Agent state, readiness, summary/detail
# --------------------------------------------------------------------------- #
class AgentStateOut(_Out):
    lifecycle_state: str
    readiness_state: str
    display_state: str
    environment: str


class BlockerOut(_Out):
    code: str
    status: str
    evidence_ref: Optional[str] = None
    last_checked: Optional[datetime] = None
    externally_verifiable: bool
    blocked_required: bool
    user_action_available: bool


class ReadinessOut(_Out):
    lifecycle_state: str
    readiness_state: str
    display_state: str
    environment: str
    blockers: list[BlockerOut]


class AgentSummaryOut(_Out):
    id: int
    environment: str
    lifecycle_state: str
    display_state: str
    created_at: datetime
    updated_at: datetime


class AgentDetailOut(_Out):
    id: int
    environment: str
    state: AgentStateOut
    active_strategy_version_id: Optional[int] = None
    active_mandate_version_id: Optional[int] = None
    venue_account_index: Optional[int] = None
    created_at: datetime
    updated_at: datetime


# --------------------------------------------------------------------------- #
# Versions / risk / provisioning
# --------------------------------------------------------------------------- #
class StrategyVersionOut(_Out):
    id: int
    version_number: int
    version_label: str
    content_hash: str
    activated_at: Optional[datetime] = None
    created_at: datetime


class MandateVersionOut(_Out):
    id: int
    version_number: int
    content_hash: str
    max_leverage: str
    max_position_notional_per_market: str
    max_total_deployed_margin: str
    max_single_order_notional: str
    created_at: datetime


class EffectiveRiskOut(_Out):
    id: int
    mandate_version_id: int
    approved_limit: str
    effective_limit: str
    additional_awaiting_authorization: str
    status: str
    created_at: datetime


class ProvisioningOut(_Out):
    environment: str
    subaccount_bound: bool
    subaccount_index: Optional[int] = None
    signer_policy_status: Optional[str] = None
    credential_registered: bool
    status: str


# --------------------------------------------------------------------------- #
# Execution reads
# --------------------------------------------------------------------------- #
class PositionOut(_Out):
    market: str
    signed_size: str
    avg_entry_price: str
    position_value: str
    unrealized_pnl: str  # clearly non-authoritative/indicative in the UI
    liquidation_price: Optional[str] = None
    observed_at: datetime


class BalanceOut(_Out):
    collateral: str
    available_balance: str
    total_asset_value: str
    observed_at: datetime
    reconciliation_fresh: bool


class OrderOut(_Out):
    client_order_index: int
    market: str
    side: str
    order_type: str
    reduce_only: bool
    state: str
    quantity: str
    limit_price: Optional[str] = None
    cumulative_filled_qty: str
    average_fill_price: Optional[str] = None
    strategy_version_id: Optional[int] = None
    mandate_version_id: Optional[int] = None
    submitted_at: Optional[datetime] = None
    acknowledged_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None


class FillOut(_Out):
    client_order_index: int
    market: str
    size: str
    price: str
    fee: str
    is_maker: bool
    filled_at: datetime


# --------------------------------------------------------------------------- #
# Timeline
# --------------------------------------------------------------------------- #
class TimelineEventOut(_Out):
    event_type: str
    occurred_at: datetime
    summary: str
    # UNKNOWN is presented as "outcome unknown; new exposure blocked;
    # reconciliation underway" — never simply "failed".
    unknown_execution: bool = False
    reference: Optional[str] = None


class TimelineOut(_Out):
    events: list[TimelineEventOut]


# --------------------------------------------------------------------------- #
# Reconciliation / incidents / emergency / recovery / withdrawal
# --------------------------------------------------------------------------- #
class ReconciliationOut(_Out):
    fresh: bool
    last_reconciled_at: Optional[datetime] = None
    open_incident_count: int
    unknown_order_count: int


class IncidentOut(_Out):
    id: int
    kind: str
    reason: str
    severity: str
    resolved: bool
    detected_at: datetime
    resolved_at: Optional[datetime] = None


class EmergencyStatusOut(_Out):
    state: str
    remaining_exposure: str
    current_emergency_slippage_bps: Optional[str] = None
    max_approved_slippage_bps: Optional[str] = None
    next_retry_at: Optional[datetime] = None
    signer_available: bool
    venue_available: bool
    stale_pricing: bool


class RecoveryGateOut(_Out):
    code: str
    satisfied: bool


class RecoveryStatusOut(_Out):
    mode: str  # manual | automatic
    stability_seconds_required: int
    stability_seconds_elapsed: int
    timer_reset: bool
    manual_only: bool
    gates: list[RecoveryGateOut]


class WithdrawalConditionOut(_Out):
    condition_code: str
    ok: bool
    current_value: str
    required_value: str
    manual_review: bool


class WithdrawalReadinessOut(_Out):
    ready: bool
    requires_manual_review: bool
    conditions: list[WithdrawalConditionOut]


# --------------------------------------------------------------------------- #
# Funding / creation fee / fees
# --------------------------------------------------------------------------- #
class FundingCallOut(_Out):
    kind: Literal["approve", "deposit"]
    to: str
    selector: str
    calldata: str


class FundingIntentOut(_Out):
    intent_id: int
    environment: str
    chain_id: int
    token_address: str
    token_decimals: int
    amount_base_units: int
    amount: str
    spender: str
    destination_contract: str
    recipient_account_index: int
    registry_version: int
    expires_at: datetime
    state: str
    calls: list[FundingCallOut]


class DepositStatusOut(_Out):
    intent_id: int
    state: str
    tx_hash: Optional[str] = None
    # "funded" is never shown until SETTLED (Lighter credit + clean recon)
    settled: bool
    unmet_condition: Optional[str] = None


class CreationFeeOut(_Out):
    fee_intent_id: str
    environment: str
    amount_base_units: int  # exactly 20_000_000
    latest_step: str
    refund_owed: bool
    refunded: bool
    live_ready: bool  # always false on fee settlement alone


class FeeObligationOut(_Out):
    fee_event_id: int
    realization_event_id: int
    performance_fee: str
    obligation_state: str  # ACCRUED_UNPAID ...
    accounting_ruleset_version: str
    created_at: datetime


class HwmOut(_Out):
    hwm_value: str
    cumulative_performance: str
    hwm_version: int
    accounting_ruleset_version: str


# --------------------------------------------------------------------------- #
# Eligibility / notifications
# --------------------------------------------------------------------------- #
class EligibilityOut(_Out):
    state: str  # APPROVED / REJECTED / UNKNOWN / MANUAL_REVIEW / EXPIRED / PROVIDER_UNAVAILABLE
    reason_class: Optional[str] = None  # generic class only; never detailed screening data
    policy_version: Optional[int] = None
    expires_at: Optional[datetime] = None
    checked_at: Optional[datetime] = None


class EmailReadinessOut(_Out):
    verified: bool
    status: Optional[str] = None
    expires_at: Optional[datetime] = None


class PushReadinessOut(_Out):
    ready: bool
    tested_device_count: int


class NotificationReadinessOut(_Out):
    email: EmailReadinessOut
    push: PushReadinessOut
    eligibility_approved: bool
    mainnet_notification_ready: bool


class NotificationOut(_Out):
    id: int
    incident_id: str
    event_type: str
    material_state_version: int
    channel: str
    final_status: str
    unread: bool
    created_at: datetime


class NotificationListOut(_Out):
    notifications: list[NotificationOut]


# --------------------------------------------------------------------------- #
# Backtest (clearly historical)
# --------------------------------------------------------------------------- #
class BacktestOut(_Out):
    id: int
    status: str
    # Mandatory truthful labeling — never expected/predicted performance.
    is_historical: Literal[True] = True
    based_on_past_data: Literal[True] = True
    not_live_execution: Literal[True] = True
    not_a_prediction: Literal[True] = True
    not_a_guarantee: Literal[True] = True
    result_summary: Optional[dict] = None
    created_at: datetime


# --------------------------------------------------------------------------- #
# Command request bodies (state-changing; all require Idempotency-Key)
# --------------------------------------------------------------------------- #
class AgentDraftIn(_Out):
    environment: Literal["testnet", "mainnet"]
    strategy_agent_id: int


class StrategyVersionIn(_Out):
    version_label: str = Field(default="", max_length=120)
    strategy_config: dict


class BacktestIn(_Out):
    strategy_version_id: int
    market: str
    start: datetime
    end: datetime


class MandateIn(_Out):
    max_leverage: str
    max_position_notional_per_market: str
    max_total_deployed_margin: str
    max_single_order_notional: str
    daily_loss_halt: str
    max_drawdown: str
    normal_slippage_bps: str
    max_emergency_slippage_bps: str


class AdditionalRiskIn(_Out):
    mandate_version_id: int
    additional_deployed_margin: str


class FundingIntentIn(_Out):
    amount_base_units: int
    intent_nonce: str
    user_wallet: str


class TrackDepositIn(_Out):
    tx_hash: str


class ActivationIn(_Out):
    environment: Literal["testnet", "mainnet"]
    strategy_version_id: int
    mandate_version_id: int
    effective_risk_authorization_id: int
    confirmations: dict  # each risk acknowledged separately; validated server-side


class HaltIn(_Out):
    reason: str = Field(max_length=200)


class RecoveryActionIn(_Out):
    mode: Literal["manual", "automatic"]


class EmailVerifyRequestIn(_Out):
    email: str = Field(max_length=254)


class EmailVerifyConfirmIn(_Out):
    token: str


class PushRegisterIn(_Out):
    provider: str
    endpoint_ref: str


class PushTestIn(_Out):
    provider: str
    endpoint_ref: str


class CommandAcceptedOut(_Out):
    ok: bool = True
    operation_reference: str
    state: Optional[str] = None
