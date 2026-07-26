"""Pydantic contracts for the versioned V1 API."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import math
import unicodedata
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from .compatibility import CompatibilityStatus
from .domain import AgentStatus, VaultStatus
from .feature_flags import FeatureFlag
from .redaction import contains_secret


class AgentCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    ticker: str = Field(default="", max_length=12)
    description: str = Field(default="", max_length=4000)
    visibility: Literal["private", "unlisted", "public"] = "private"
    agent_type: Literal["custom", "template"] = "custom"


class AgentIdentityCreate(AgentCreateRequest):
    """Identity portion of a transactionally created agent aggregate."""


class AgentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    ticker: str | None = Field(default=None, max_length=12)
    description: str | None = Field(default=None, max_length=4000)
    avatar_url: str | None = Field(default=None, max_length=2000)
    visibility: Literal["private", "unlisted", "public"] | None = None


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    owner_user_id: int | None
    owner_wallet_address: str
    name: str
    slug: str | None
    ticker: str
    description: str
    avatar_url: str
    status: AgentStatus
    visibility: str
    current_version_id: int | None
    vault_id: int | None
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None
    archived_at: datetime | None


class AgentVersionCreateRequest(BaseModel):
    version_number: int = Field(ge=1)
    version_label: str = Field(default="", max_length=80)
    strategy_type: str = Field(default="custom", max_length=80)
    strategy_config: dict = Field(default_factory=dict)
    runtime_protocol_version: str = Field(default="3.0", max_length=40)
    system_prompt: str = Field(default="", max_length=100_000)
    model_provider: str = Field(default="", max_length=80)
    model_name: str = Field(default="", max_length=120)
    source_commit: str = Field(default="", max_length=128)
    source_repository: str = Field(default="", max_length=500)
    changelog: str = Field(default="", max_length=4000)


class InitialAgentVersionCreate(AgentVersionCreateRequest):
    version_number: Literal[1] = 1


class AgentVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_id: int
    version_number: int
    version_label: str
    strategy_type: str
    strategy_config: dict
    runtime_protocol_version: str
    system_prompt: str
    model_provider: str
    model_name: str
    source_commit: str
    source_repository: str
    changelog: str
    created_by: int | None
    created_at: datetime
    activated_at: datetime | None
    retired_at: datetime | None


class AgentApiKeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deployment_id: int
    scopes: list[str] = Field(min_length=1, max_length=10)
    expires_at: datetime | None = None


class LegacyAgentApiKeyCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deployment_id: int | None = None
    scopes: list[str] = Field(min_length=1, max_length=8)
    environment: Literal["paper", "shadow", "restricted_live"] | None = None
    expires_at: datetime | None = None


class AgentApiKeyMetadataOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_id: int
    deployment_id: int | None
    key_prefix: str
    scopes: list[str]
    environment: str
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime
    replacement_key_id: int | None
    replaced_key_id: int | None


class AgentApiKeyCreatedOut(AgentApiKeyMetadataOut):
    plaintext: str = Field(description="Show-once credential; never persisted or replayed")


class AgentApiKeyOut(BaseModel):
    id: int
    agent_id: int
    deployment_id: int | None
    key_prefix: str
    scopes: list[str]
    environment: str
    expires_at: datetime | None
    last_used_at: datetime | None = None
    revoked_at: datetime | None
    created_at: datetime
    replacement_key_id: int | None = None
    replaced_key_id: int | None = None
    plaintext: str | None = Field(
        default=None,
        description="Returned only on first creation and never persisted.",
    )
    replayed: bool = False


DECIMAL_PATTERN = r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$"
MAX_ALLOWED_MARKETS = 100
MAX_ALLOWED_MARKET_LENGTH = 120
MAX_ALLOWED_ORDER_TYPES = 16
MAX_ALLOWED_ORDER_TYPE_LENGTH = 40
AllowedMarket = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_ALLOWED_MARKET_LENGTH)
]
AllowedOrderType = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_ALLOWED_ORDER_TYPE_LENGTH)
]


class VaultCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    capacity: str = Field(pattern=DECIMAL_PATTERN)


class PaperVaultCreate(VaultCreateRequest):
    base_asset: Literal["USDC"] = "USDC"


class VaultOut(BaseModel):
    id: int
    agent_id: int
    name: str
    base_asset: str
    mode: str
    status: VaultStatus
    capacity: str = Field(description="Fixed-precision decimal string.")
    minimum_deposit: str = Field(description="Fixed-precision decimal string.")
    maximum_deposit_per_user: str = Field(description="Fixed-precision decimal string.")
    total_shares: str = Field(description="Fixed-precision decimal string.")
    gross_asset_value: str = Field(description="Fixed-precision decimal string.")
    net_asset_value: str = Field(description="Fixed-precision decimal string.")
    share_price: str = Field(description="Fixed-precision decimal string.")
    high_water_mark: str = Field(description="Fixed-precision decimal string.")
    performance_fee_bps: int
    protocol_fee_share_bps: int
    deposits_enabled: bool
    withdrawals_enabled: bool
    created_at: datetime
    updated_at: datetime


class VaultStateRequest(BaseModel):
    status: VaultStatus


class VaultRiskLimitsRequest(BaseModel):
    max_leverage: str = Field(pattern=DECIMAL_PATTERN)
    max_position_notional: str = Field(pattern=DECIMAL_PATTERN)
    max_position_pct_nav: str = Field(pattern=DECIMAL_PATTERN)
    max_total_exposure_pct_nav: str = Field(pattern=DECIMAL_PATTERN)
    max_market_exposure_pct_nav: str = Field(pattern=DECIMAL_PATTERN)
    max_daily_loss_pct: str = Field(pattern=DECIMAL_PATTERN)
    max_drawdown_pct: str = Field(pattern=DECIMAL_PATTERN)
    max_order_notional: str = Field(pattern=DECIMAL_PATTERN)
    max_orders_per_minute: int = Field(ge=0)
    max_slippage_bps: int = Field(ge=0, le=10_000)
    minimum_liquidity: str = Field(pattern=DECIMAL_PATTERN)
    allowed_markets: list[AllowedMarket] = Field(
        default_factory=list, max_length=MAX_ALLOWED_MARKETS
    )
    allowed_order_types: list[AllowedOrderType] = Field(
        default_factory=list, max_length=MAX_ALLOWED_ORDER_TYPES
    )
    cooldown_seconds: int = Field(ge=0)
    close_only: bool = False


class VaultRiskLimitsOut(VaultRiskLimitsRequest):
    vault_id: int
    created_at: datetime
    updated_at: datetime


class DraftDeploymentCreate(BaseModel):
    agent_version_id: int | None = Field(default=None, gt=0)
    environment: Literal["paper"] = "paper"
    mode: Literal["paper"] = "paper"
    spec_hash: str = Field(min_length=1, max_length=128)


class DeploymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_id: int
    agent_version_id: int | None
    runtime_id: int | None
    spec_hash: str
    owner_address: str
    mode: str
    environment: str
    status: str
    status_reason: str
    state_version: int
    last_heartbeat_at: datetime | None
    started_at: datetime | None
    stopped_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AgentAggregateCreateRequest(BaseModel):
    identity: AgentIdentityCreate
    version: InitialAgentVersionCreate
    vault: PaperVaultCreate
    risk_limits: VaultRiskLimitsRequest
    deployment: DraftDeploymentCreate


class AgentAggregateOut(BaseModel):
    agent: AgentOut
    version: AgentVersionOut
    vault: VaultOut
    risk_limits: VaultRiskLimitsOut
    deployment: DeploymentOut


class DeveloperRuntimeProjectionOut(BaseModel):
    """Owner-facing, backend-attested inputs for custom-runtime setup."""

    version: AgentVersionOut
    deployment: DeploymentOut
    risk_limits: VaultRiskLimitsOut
    protocol_version: str
    sdk_version: str
    compatibility: CompatibilityStatus
    agent_version_number: int


class RuntimeCapabilitiesOut(BaseModel):
    protocol_version: str
    minimum_protocol_version: str
    sdk_version: str
    recommended_sdk_version: str
    paper_only: bool
    compatibility: CompatibilityStatus
    environment: str
    allowed_scopes: list[str]
    forbidden_scopes: list[str]
    effective_scopes: list[str]
    execution_enabled: bool
    readiness_live_intents_enabled: bool


class RuntimePositionOut(BaseModel):
    market: str
    side: str
    quantity: str = Field(description="Fixed-precision decimal string.")
    entry_price: str = Field(description="Fixed-precision decimal string.")
    mark_price: str = Field(description="Fixed-precision decimal string.")
    notional: str = Field(description="Fixed-precision decimal string.")
    leverage: str = Field(description="Fixed-precision decimal string.")
    unrealized_pnl: str = Field(description="Fixed-precision decimal string.")
    realized_pnl: str = Field(description="Fixed-precision decimal string.")
    liquidation_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when available."
    )
    status: str
    opened_at: datetime
    updated_at: datetime


class RuntimeRiskLimitsOut(BaseModel):
    vault_id: int
    max_leverage: str
    max_position_notional: str
    max_position_pct_nav: str
    max_total_exposure_pct_nav: str
    max_market_exposure_pct_nav: str
    max_daily_loss_pct: str
    max_drawdown_pct: str
    max_order_notional: str
    max_orders_per_minute: int
    max_slippage_bps: int
    minimum_liquidity: str
    allowed_markets: list[AllowedMarket] = Field(max_length=MAX_ALLOWED_MARKETS)
    allowed_order_types: list[AllowedOrderType] = Field(
        max_length=MAX_ALLOWED_ORDER_TYPES
    )
    cooldown_seconds: int
    close_only: bool
    updated_at: datetime


class RuntimeCandle(BaseModel):
    timestamp: datetime
    open: str
    high: str
    low: str
    close: str
    volume: str


class RuntimeMarketDataOut(BaseModel):
    market: str
    timeframe: str
    candles: list[RuntimeCandle]
    mark_price: str | None
    bid: str | None
    ask: str | None
    spread_bps: str | None
    recent_volume: str | None
    funding_rate: str | None
    open_interest: str | None
    price_change_pct: str | None
    timestamp: datetime
    source: str
    freshness_seconds: int
    freshness: Literal["fresh", "aging", "stale"]


class RuntimeMarketDataQuery(BaseModel):
    markets: str = Field(min_length=1, max_length=2000)
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"] = "1m"
    limit: int = Field(default=100, ge=1, le=500)


class RuntimeContextOut(BaseModel):
    agent_id: int
    agent_name: str
    agent_version_id: int
    agent_version_number: int
    deployment_id: int
    deployment_mode: str
    deployment_status: str
    vault_id: int
    base_asset: Literal["USDC"]
    simulated_cash: str
    nav: str
    positions: list[RuntimePositionOut]
    risk_limits: RuntimeRiskLimitsOut
    allowed_markets: list[AllowedMarket] = Field(max_length=MAX_ALLOWED_MARKETS)
    allowed_order_types: list[AllowedOrderType] = Field(
        max_length=MAX_ALLOWED_ORDER_TYPES
    )
    compatibility: CompatibilityStatus
    feature_flags: dict[str, bool]
    close_only: bool
    must_stop: bool
    server_time: datetime


class HeartbeatRequest(BaseModel):
    runtime_boot_id: str = Field(min_length=16, max_length=128)
    sequence: int = Field(ge=0)
    runtime_status: Literal["starting", "healthy", "degraded", "stopping"]
    runtime_language: str = Field(min_length=1, max_length=40)
    strategy_status: str = Field(default="", max_length=80)
    uptime_seconds: int = Field(ge=0)
    metadata: dict = Field(default_factory=dict)

    @field_validator(
        "runtime_boot_id", "runtime_language", "strategy_status", mode="before"
    )
    @classmethod
    def normalize_runtime_text(cls, value: Any) -> Any:
        return _normalize_runtime_text(value) if isinstance(value, str) else value

    @field_validator("metadata")
    @classmethod
    def normalize_metadata(cls, value: dict) -> dict:
        return _normalize_bounded_heartbeat_metadata(value)


class HeartbeatOut(BaseModel):
    next_heartbeat_seconds: int
    server_time: datetime
    deployment_state: str
    state_version: int
    close_only: bool
    must_stop: bool


_MAX_RUNTIME_JSON_DEPTH = 6
_MAX_RUNTIME_JSON_NODES = 500
_MAX_HEARTBEAT_METADATA_ITEMS = 50
_MAX_RUNTIME_JSON_KEY_LENGTH = 120
_MAX_RUNTIME_JSON_STRING_LENGTH = 4096
_TRUNCATED_RUNTIME_VALUE = "[TRUNCATED]"


def _normalize_runtime_text(value: str) -> str:
    """Normalize untrusted display text without preserving control characters."""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(
        character
        if unicodedata.category(character) not in {"Cc", "Cf"}
        else " "
        for character in normalized
    ).strip()


def _normalize_runtime_json(value: Any) -> Any:
    if isinstance(value, str):
        return _normalize_runtime_text(value)
    if isinstance(value, list):
        return [_normalize_runtime_json(item) for item in value]
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            safe_key = _normalize_runtime_text(key)
            if safe_key in normalized:
                raise ValueError("structured runtime data has colliding normalized keys")
            normalized[safe_key] = _normalize_runtime_json(item)
        return normalized
    return value


def _normalize_bounded_heartbeat_metadata(value: dict) -> dict:
    """Iteratively normalize heartbeat metadata within storage-safe bounds."""
    root: list[Any] = []
    stack: list[tuple[Any, int, dict[str, Any] | list[Any], str | None]] = [
        (value, 0, root, None)
    ]
    nodes = 0

    def assign(
        parent: dict[str, Any] | list[Any], key: str | None, item: Any
    ) -> None:
        if isinstance(parent, list):
            parent.append(item)
        else:
            assert key is not None
            parent[key] = item

    while stack:
        current, depth, parent, key = stack.pop()
        if nodes >= _MAX_RUNTIME_JSON_NODES:
            assign(parent, key, _TRUNCATED_RUNTIME_VALUE)
            break
        nodes += 1

        if depth > _MAX_RUNTIME_JSON_DEPTH:
            assign(parent, key, _TRUNCATED_RUNTIME_VALUE)
            continue
        if isinstance(current, str):
            normalized = _normalize_runtime_text(current)
            if len(normalized) > _MAX_RUNTIME_JSON_STRING_LENGTH:
                normalized = (
                    normalized[:_MAX_RUNTIME_JSON_STRING_LENGTH]
                    + _TRUNCATED_RUNTIME_VALUE
                )
            assign(parent, key, normalized)
            continue
        if isinstance(current, dict):
            normalized_dict: dict[str, Any] = {}
            assign(parent, key, normalized_dict)
            selected: list[tuple[str, Any]] = []
            normalized_keys: set[str] = set()
            for index, (raw_key, item) in enumerate(current.items()):
                if index >= _MAX_HEARTBEAT_METADATA_ITEMS:
                    break
                safe_key = _normalize_runtime_text(raw_key)
                if safe_key in normalized_keys:
                    raise ValueError(
                        "structured runtime data has colliding normalized keys"
                    )
                normalized_keys.add(safe_key)
                selected.append((safe_key, item))
            if len(current) > _MAX_HEARTBEAT_METADATA_ITEMS:
                marker_key = "_truncated"
                suffix = 2
                while marker_key in normalized_keys:
                    marker_key = f"_truncated_{suffix}"
                    suffix += 1
                stack.append(
                    (True, depth + 1, normalized_dict, marker_key)
                )
            stack.extend(
                (item, depth + 1, normalized_dict, safe_key)
                for safe_key, item in reversed(selected)
            )
            continue
        if isinstance(current, list):
            normalized_list: list[Any] = []
            assign(parent, key, normalized_list)
            selected_items = current[:_MAX_HEARTBEAT_METADATA_ITEMS]
            if len(current) > _MAX_HEARTBEAT_METADATA_ITEMS:
                stack.append(
                    (_TRUNCATED_RUNTIME_VALUE, depth + 1, normalized_list, None)
                )
            stack.extend(
                (item, depth + 1, normalized_list, None)
                for item in reversed(selected_items)
            )
            continue
        assign(parent, key, current)

    normalized = root[0] if root else {}
    return normalized if isinstance(normalized, dict) else {}


def _validate_runtime_json(value: Any) -> Any:
    """Reject non-JSON, pathologically deep, or unbounded structured telemetry."""
    stack: list[tuple[Any, int]] = [(value, 0)]
    nodes = 0
    while stack:
        current, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_RUNTIME_JSON_NODES:
            raise ValueError("structured runtime data has too many values")
        if depth > _MAX_RUNTIME_JSON_DEPTH:
            raise ValueError("structured runtime data is too deeply nested")
        if current is None or isinstance(current, bool):
            continue
        if isinstance(current, int):
            if current.bit_length() > 4096:
                raise ValueError("structured runtime data contains an oversized integer")
            continue
        if isinstance(current, float):
            if not math.isfinite(current):
                raise ValueError("structured runtime data contains a non-finite number")
            continue
        if isinstance(current, str):
            if len(current) > _MAX_RUNTIME_JSON_STRING_LENGTH:
                raise ValueError("structured runtime data contains an oversized string")
            continue
        if isinstance(current, dict):
            for key, item in current.items():
                if not isinstance(key, str) or len(key) > _MAX_RUNTIME_JSON_KEY_LENGTH:
                    raise ValueError("structured runtime data contains an invalid key")
                stack.append((item, depth + 1))
            continue
        if isinstance(current, list):
            stack.extend((item, depth + 1) for item in current)
            continue
        raise ValueError("structured runtime data must contain only JSON values")
    return _normalize_runtime_json(value)


class _RuntimeWriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DecisionRequest(_RuntimeWriteRequest):
    decision_type: str = Field(min_length=1, max_length=80)
    summary: str = Field(min_length=1, max_length=500)
    reasoning: str = Field(default="", max_length=8000)
    evidence: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    confidence: Decimal | None = Field(default=None, ge=0, le=1, max_digits=18, decimal_places=12)
    trade_intent_id: int | None = Field(default=None, ge=1)

    @field_validator("decision_type", "summary", "reasoning", mode="before")
    @classmethod
    def normalize_text(cls, value: Any) -> Any:
        return _normalize_runtime_text(value) if isinstance(value, str) else value

    @field_validator("evidence")
    @classmethod
    def validate_evidence(cls, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return _validate_runtime_json(value)


class DecisionAcceptedOut(BaseModel):
    id: int
    status: Literal["recorded"] = "recorded"
    untrusted_claim: bool = True


class RuntimeLogEntry(_RuntimeWriteRequest):
    level: Literal["debug", "info", "warning", "error"]
    message: str = Field(min_length=1, max_length=8000)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("message", mode="before")
    @classmethod
    def normalize_message(cls, value: Any) -> Any:
        return _normalize_runtime_text(value) if isinstance(value, str) else value

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_runtime_json(value)


class LogBatchRequest(_RuntimeWriteRequest):
    batch_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    logs: list[RuntimeLogEntry] = Field(min_length=1, max_length=100)
    readiness_run_id: int | None = Field(default=None, ge=1)

    @field_validator("batch_id")
    @classmethod
    def reject_secret_batch_id(cls, value: str) -> str:
        if contains_secret(value):
            raise ValueError("runtime identifier contains secret-shaped data")
        return value


class LogBatchAcceptedOut(BaseModel):
    id: int
    status: Literal["recorded"] = "recorded"
    log_count: int = Field(ge=1, le=100)


class TradeIntentRequest(_RuntimeWriteRequest):
    client_intent_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    market: str = Field(min_length=1, max_length=120)
    # Phase 3 vocabulary: `action` says what happens to the position and `side`
    # says which direction that position is. The Phase 2 buy/sell spelling could
    # not express "reduce a short" without ambiguity. `action` is required: a
    # trade intent that does not say what it does to the position is not a
    # complete instruction, and the risk engine's exposure rules key off it.
    action: Literal["open", "increase", "reduce", "close"]
    side: Literal["long", "short"]
    order_type: Literal["market", "limit"] = "market"
    # Exactly one of these two arrives for an opening/reducing intent; the
    # orchestration derives the other from the book. A `close` carries neither
    # -- it flattens whatever the position holds.
    notional_usd: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    limit_price: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    reduce_only: bool = False
    time_in_force: Literal["gtc", "ioc", "fok"] = "gtc"
    reason: str = Field(default="", max_length=2000)
    confidence: Decimal | None = Field(default=None, ge=0, le=1, max_digits=18, decimal_places=12)
    metadata: dict[str, Any] = Field(default_factory=dict)
    readiness_run_id: int | None = Field(default=None, ge=1)

    @field_validator("client_intent_id")
    @classmethod
    def reject_secret_client_intent_id(cls, value: str) -> str:
        if contains_secret(value):
            raise ValueError("runtime identifier contains secret-shaped data")
        return value

    @field_validator("market", mode="before")
    @classmethod
    def normalize_market(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("reason", mode="before")
    @classmethod
    def normalize_reason(cls, value: Any) -> Any:
        return _normalize_runtime_text(value) if isinstance(value, str) else value

    @field_validator("metadata")
    @classmethod
    def validate_metadata(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_runtime_json(value)

    @model_validator(mode="after")
    def validate_trade_shape(self) -> "TradeIntentRequest":
        if self.action == "close":
            if self.notional_usd is not None or self.quantity is not None:
                raise ValueError("a close intent must not carry a sizing method")
        else:
            provided = sum(
                value is not None for value in (self.notional_usd, self.quantity)
            )
            if provided != 1:
                raise ValueError("exactly one of notional_usd or quantity is required")
        if self.order_type == "limit" and self.limit_price is None:
            raise ValueError("limit_price is required for a limit intent")
        if self.order_type != "limit" and self.limit_price is not None:
            raise ValueError("limit_price is only valid for a limit intent")
        # A reduce or a close only ever sheds exposure; forcing the flag closed
        # here means neither the store nor the engine can be handed a
        # risk-decreasing action that claims it may increase the position.
        if self.action in {"reduce", "close"}:
            self.reduce_only = True
        return self


class TradeIntentAcceptedOut(BaseModel):
    id: int
    status: Literal["received"] = "received"
    execution_enabled: Literal[False] = False
    readiness_run_id: int | None = None


class RiskDecisionOut(BaseModel):
    decision: Literal["approved", "rejected"]
    reason_code: str
    message: str
    limit_value: str | None = Field(
        default=None, description="Fixed-precision decimal string when quantitative."
    )
    requested_value: str | None = Field(
        default=None, description="Fixed-precision decimal string when quantitative."
    )
    evaluated_at: datetime


class TradeIntentOut(BaseModel):
    id: int
    client_intent_id: str
    status: str
    action: str
    side: str
    market: str
    risk_decision: RiskDecisionOut | None = None
    order_id: int | None = None
    order_status: str | None = None
    created_at: datetime


class OrderOut(BaseModel):
    id: int
    trade_intent_id: int
    vault_id: int
    execution_mode: str
    venue: str
    market: str
    side: str
    action: str
    order_type: str
    time_in_force: str
    reduce_only: bool
    status: str
    quantity: str = Field(description="Fixed-precision decimal string.")
    filled_quantity: str = Field(description="Fixed-precision decimal string.")
    remaining_quantity: str = Field(description="Fixed-precision decimal string.")
    notional: str = Field(description="Fixed-precision decimal string.")
    limit_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    average_fill_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when filled."
    )
    fees_paid: str = Field(description="Fixed-precision decimal string.")
    rejection_code: str
    submitted_at: datetime | None
    updated_at: datetime


class OwnerRiskRuleOut(BaseModel):
    """One evaluated rule's name and verdict -- no timing, no book snapshot."""

    rule: str
    passed: bool


class OwnerRiskDecisionOut(BaseModel):
    id: int
    trade_intent_id: int
    decision: Literal["approved", "rejected"]
    reason_code: str
    message: str
    rejected_rule: str
    limit_value: str | None = Field(
        default=None, description="Fixed-precision decimal string when quantitative."
    )
    requested_value: str | None = Field(
        default=None, description="Fixed-precision decimal string when quantitative."
    )
    rules_evaluated: list[OwnerRiskRuleOut] = Field(
        description="Rule name + pass/fail only; no timing or book-snapshot internals."
    )
    created_at: datetime


class OwnerTradeIntentOut(BaseModel):
    id: int
    client_intent_id: str
    status: str
    action: str
    side: str
    market: str
    order_type: str
    requested_notional: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    requested_quantity: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    limit_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    reduce_only: bool
    time_in_force: str
    stated_reason: str = Field(
        description=(
            "The agent's own stated reason for this intent. Untrusted and "
            "unverified -- not evaluated by the risk engine."
        )
    )
    confidence: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    created_at: datetime
    processed_at: datetime | None


class OwnerCloseRequest(BaseModel):
    """Body for the owner-side reduce-only close.

    ``quantity`` absent means a full close; present means a partial reduce of
    exactly that size (the adapter refuses a size larger than the open leg).
    ``reason`` is the owner's stated, redacted reason, stored on the intent --
    unverified, exactly like the runtime's own ``reason``.
    """

    quantity: Decimal | None = Field(default=None, gt=0, max_digits=30, decimal_places=18)
    reason: str = Field(default="", max_length=500)


class OwnerOrderOut(BaseModel):
    id: int
    trade_intent_id: int
    vault_id: int
    execution_mode: str
    venue: str
    market: str
    side: str
    action: str
    order_type: str
    time_in_force: str
    reduce_only: bool
    status: str
    quantity: str = Field(description="Fixed-precision decimal string.")
    filled_quantity: str = Field(description="Fixed-precision decimal string.")
    remaining_quantity: str = Field(description="Fixed-precision decimal string.")
    notional: str = Field(description="Fixed-precision decimal string.")
    limit_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    average_fill_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when filled."
    )
    fees_paid: str = Field(description="Fixed-precision decimal string.")
    rejection_code: str
    submitted_at: datetime | None
    updated_at: datetime


class OwnerFillOut(BaseModel):
    id: int
    order_id: int
    venue_fill_id: str
    quantity: str = Field(description="Fixed-precision decimal string.")
    price: str = Field(description="Fixed-precision decimal string.")
    notional: str = Field(description="Fixed-precision decimal string.")
    fee: str = Field(description="Fixed-precision decimal string.")
    fee_asset: str
    liquidity_type: str
    is_maker: bool
    filled_at: datetime
    created_at: datetime


class OwnerPositionOut(BaseModel):
    id: int
    market: str
    side: str
    quantity: str = Field(description="Fixed-precision decimal string.")
    entry_price: str = Field(description="Fixed-precision decimal string.")
    mark_price: str = Field(description="Fixed-precision decimal string.")
    notional: str = Field(description="Fixed-precision decimal string.")
    leverage: str = Field(description="Fixed-precision decimal string.")
    unrealized_pnl: str = Field(description="Fixed-precision decimal string.")
    realized_pnl: str = Field(description="Fixed-precision decimal string.")
    fees_paid: str = Field(description="Fixed-precision decimal string.")
    funding_paid: str = Field(description="Fixed-precision decimal string.")
    liquidation_price: str | None = Field(
        default=None, description="Fixed-precision decimal string when available."
    )
    status: str
    opened_at: datetime
    updated_at: datetime
    closed_at: datetime | None


class OwnerRiskStateOut(BaseModel):
    vault_id: int
    close_only: bool
    close_only_reason: str
    close_only_since: datetime | None
    requires_manual_reset: bool
    day_start_nav: str = Field(description="Fixed-precision decimal string.")
    peak_nav: str = Field(description="Fixed-precision decimal string.")
    updated_at: datetime


class OwnerTradeIntentPageOut(BaseModel):
    items: list[OwnerTradeIntentOut]
    next_cursor: int | None = Field(
        default=None, description="Pass as `cursor` to fetch the next page; null on the last page."
    )


class OwnerRiskDecisionPageOut(BaseModel):
    items: list[OwnerRiskDecisionOut]
    next_cursor: int | None = None


class OwnerOrderPageOut(BaseModel):
    items: list[OwnerOrderOut]
    next_cursor: int | None = None


class OwnerFillPageOut(BaseModel):
    items: list[OwnerFillOut]
    next_cursor: int | None = None


class ReadinessResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    test_name: str
    status: Literal["passed", "failed"]
    request_id: str
    referenced_resource_type: str
    referenced_resource_id: str
    failure_code: str
    diagnostic_details: dict[str, Any]
    completed_at: datetime


class ReadinessRunOut(BaseModel):
    id: int
    historical_status: Literal["running", "passed", "failed"]
    current_validity: Literal["CURRENT", "STALE"]
    validity_reasons: list[str]
    results: list[ReadinessResultOut]
    started_at: datetime
    completed_at: datetime | None


class StreamTicketOut(BaseModel):
    ticket: str
    expires_in_seconds: int


class FeatureFlagOverrideRequest(BaseModel):
    flag: FeatureFlag
    subject_type: Literal["global", "user", "agent"] = "global"
    subject_id: str = "*"
    enabled: bool


class FeatureFlagOverrideOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    flag_name: FeatureFlag
    subject_type: str
    subject_id: str
    enabled: bool
    created_by: str
    created_at: datetime
    updated_at: datetime


# --- Phase 4: paper balances ------------------------------------------------


class PaperBalanceOut(BaseModel):
    balance: str = Field(description="Fixed-precision decimal string.")
    currency: Literal["PAPER_USDC"] = "PAPER_USDC"
    initial_granted: bool = Field(
        description="Whether the one-time initial paper grant has been applied."
    )


class PaperGrantRequest(BaseModel):
    user_id: int
    amount: str = Field(description="Positive fixed-precision decimal string.")
    note: str = Field(default="", max_length=512)


class PaperGrantOut(BaseModel):
    entry_id: int
    user_id: int
    amount: str = Field(description="Fixed-precision decimal string.")
    balance_after: str = Field(description="Fixed-precision decimal string.")
    replayed: bool = False


# --- Phase 4: deposits and withdrawals --------------------------------------


class DepositQuoteRequest(BaseModel):
    amount: str = Field(description="Positive fixed-precision decimal string.")


class DepositQuoteOut(BaseModel):
    amount: str = Field(description="Fixed-precision decimal string.")
    share_price: str = Field(description="Fixed-precision decimal string.")
    estimated_shares: str = Field(description="Fixed-precision decimal string.")
    performance_fee_bps: int
    protocol_fee_share_bps: int
    vault_mode: str
    quote_expires_at: datetime
    risk_acknowledgement: str


class DepositRequest(BaseModel):
    amount: str = Field(description="Positive fixed-precision decimal string.")
    quoted_share_price: str | None = Field(
        default=None,
        description=(
            "The share price this deposit was quoted at. When present, the "
            "deposit is rejected if the live price drifted beyond the "
            "configured tolerance."
        ),
    )


class VaultTransactionOut(BaseModel):
    id: int
    vault_id: int
    transaction_type: str
    asset: str
    asset_amount: str = Field(description="Fixed-precision decimal string.")
    share_amount: str = Field(description="Fixed-precision decimal string.")
    share_price: str = Field(description="Fixed-precision decimal string.")
    status: str
    created_at: datetime
    completed_at: datetime | None
    replayed: bool = False


class WithdrawalQuoteRequest(BaseModel):
    shares: str | None = Field(
        default=None, description="Positive fixed-precision decimal string of shares."
    )
    withdraw_all: bool = Field(
        default=False, description="Withdraw the entire share balance."
    )


class WithdrawalQuoteOut(BaseModel):
    shares_to_burn: str = Field(description="Fixed-precision decimal string.")
    share_price: str = Field(description="Fixed-precision decimal string.")
    estimated_amount: str = Field(description="Fixed-precision decimal string.")
    fee: str = Field(description="Fixed-precision decimal string. Always 0 in paper V1.")
    available_liquidity: str = Field(
        description=(
            "The vault's simulated cash. Paper-only observability; not a "
            "liquidity promise and never one live mode may inherit."
        )
    )
    quote_expires_at: datetime


class WithdrawalRequest(BaseModel):
    shares: str | None = Field(
        default=None, description="Positive fixed-precision decimal string of shares."
    )
    withdraw_all: bool = Field(
        default=False, description="Withdraw the entire share balance."
    )


class InvariantFindingOut(BaseModel):
    check: str
    vault_id: int | None
    message: str
    details: dict[str, str]


class InvariantReportOut(BaseModel):
    clean: bool
    findings: list[InvariantFindingOut]


class VaultFeeConfigRequest(BaseModel):
    performance_fee_bps: int = Field(ge=0, le=10000)
    protocol_fee_share_bps: int = Field(ge=0, le=10000)


class FeeSettleRequest(BaseModel):
    period_key: str = Field(min_length=1, max_length=120)
    period_start: datetime
    period_end: datetime


class FeeReverseRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=512)


class FeeAccrualOut(BaseModel):
    id: int
    vault_id: int
    period_key: str
    period_start: datetime
    period_end: datetime
    starting_high_water_mark: str = Field(description="Fixed-precision decimal string.")
    ending_share_price: str = Field(description="Fixed-precision decimal string.")
    eligible_profit: str = Field(description="Fixed-precision decimal string.")
    gross_performance_fee: str = Field(description="Fixed-precision decimal string.")
    developer_fee: str = Field(description="Fixed-precision decimal string.")
    protocol_fee: str = Field(description="Fixed-precision decimal string.")
    new_high_water_mark: str | None = Field(description="Fixed-precision decimal string.")
    status: str
    settled_at: datetime | None
    reversal_of_id: int | None
    replayed: bool = False


# --- Phase 4: investor portfolio and public vault reads ---------------------


class PortfolioVaultRowOut(BaseModel):
    vault_id: int
    vault_name: str
    vault_status: str
    vault_mode: str
    shares: str = Field(description="Fixed-precision decimal string.")
    share_price: str | None = Field(description="Null while NAV is unavailable.")
    value: str | None = Field(description="Null while NAV is unavailable.")
    nav_status: Literal["complete", "unavailable"]
    total_deposited: str = Field(description="Fixed-precision decimal string.")
    total_withdrawn: str = Field(description="Fixed-precision decimal string.")
    average_entry_share_price: str = Field(description="Fixed-precision decimal string.")


class PortfolioSummaryOut(BaseModel):
    """Server-computed aggregates; see ``vaults/portfolio.py`` for formulas.

    ``current_value``, ``profit``, ``return_fraction`` and ``unrealized_pnl``
    are null together whenever any currently held vault is unpriced -- a
    partial sum would understate the truth, so nothing is ever silently
    treated as zero. ``total_deposited`` and ``realized_pnl`` need no live
    price. All monetary fields are null when the investor has never held a
    vault position at all.
    """

    total_deposited: str | None = Field(description="Fixed-precision decimal string.")
    current_value: str | None = Field(description="Fixed-precision decimal string.")
    profit: str | None = Field(description="Fixed-precision decimal string.")
    return_fraction: str | None = Field(description="Fixed-precision decimal string.")
    realized_pnl: str | None = Field(description="Fixed-precision decimal string.")
    unrealized_pnl: str | None = Field(description="Fixed-precision decimal string.")
    fees_paid_estimate: str = Field(
        description=(
            "Fixed-precision decimal string. Settled performance fees pro-rated by "
            "the investor's current share balance against each accrual's "
            "snapshotted total shares -- an estimate, exact only when that balance "
            "is unchanged since settlement."
        )
    )
    held_vault_count: int
    unpriced_vault_count: int


class PortfolioOut(BaseModel):
    paper_balance: str = Field(description="Fixed-precision decimal string.")
    currency: Literal["PAPER_USDC"] = "PAPER_USDC"
    vaults: list[PortfolioVaultRowOut]
    summary: PortfolioSummaryOut


class ActivityItemOut(BaseModel):
    id: int
    kind: str
    amount: str = Field(description="Signed fixed-precision decimal string.")
    balance_after: str = Field(description="Fixed-precision decimal string.")
    vault_id: int | None
    transaction_id: int | None
    note: str
    created_at: datetime


class ActivityPageOut(BaseModel):
    items: list[ActivityItemOut]
    next_cursor: int | None


class PortfolioVaultDetailOut(BaseModel):
    account: PortfolioVaultRowOut
    vault: "PublicVaultOut"


class PublicVaultOut(BaseModel):
    """The public vault card. Deliberately carries no investor account data."""

    id: int
    name: str
    mode: str
    status: str
    share_price: str = Field(description="Fixed-precision decimal string.")
    net_asset_value: str = Field(description="Fixed-precision decimal string.")
    capacity: str = Field(description="Fixed-precision decimal string.")
    minimum_deposit: str = Field(description="Fixed-precision decimal string.")
    maximum_deposit_per_user: str = Field(description="Fixed-precision decimal string.")
    performance_fee_bps: int
    protocol_fee_share_bps: int
    deposits_enabled: bool
    withdrawals_enabled: bool
    vault_age_seconds: int
    created_at: datetime


class VaultPerformanceOut(BaseModel):
    return_24h: str | None
    return_7d: str | None
    return_30d: str | None
    return_all_time: str | None
    current_drawdown: str | None
    max_drawdown: str | None
    volatility: str | None
    best_day: str | None
    worst_day: str | None
    win_rate: str | None
    profit_factor: str | None
    average_leverage: str | None
    peak_leverage: str | None
    trade_count: int
    vault_age_seconds: int
    calculation_version: int


class NavPointOut(BaseModel):
    timestamp: datetime
    share_price: str = Field(description="Fixed-precision decimal string.")
    net_assets: str = Field(description="Fixed-precision decimal string.")
    status: Literal["complete", "unavailable"]


class NavSeriesOut(BaseModel):
    vault_id: int
    interval: Literal["raw", "hour", "day"]
    points: list[NavPointOut]


class DeveloperEarningsSplitOut(BaseModel):
    gross: str | None = Field(description="Fixed-precision decimal string.")
    developer: str | None = Field(description="Fixed-precision decimal string.")
    protocol: str | None = Field(description="Fixed-precision decimal string.")


class DeveloperEarningsOut(BaseModel):
    simulated: Literal[True] = True
    vault_id: int
    currency: Literal["PAPER_USDC"] = "PAPER_USDC"
    nav_available: bool
    gross_vault_profit: str | None
    high_water_mark: str
    current_share_price: str | None
    eligible_profit: str | None
    pending_accrual: DeveloperEarningsSplitOut
    settled: DeveloperEarningsSplitOut


class FeeAccrualPageOut(BaseModel):
    items: list[FeeAccrualOut]
    next_cursor: int | None


# --- Phase 5A: public, unauthenticated marketplace explore -------------------


class ExploreDeveloperOut(BaseModel):
    """The public developer identity: never the full wallet address."""

    id: int | None = Field(description="The developer's user id, when one exists yet.")
    display_name: str = Field(
        description="Chosen display name, or a truncated wallet address as a fallback."
    )


class ExploreAgentCardOut(BaseModel):
    """One marketplace card. Sourced entirely from ``VaultMarketplaceMetrics``."""

    agent_id: int
    vault_id: int
    name: str
    slug: str | None
    ticker: str
    avatar_url: str
    developer: ExploreDeveloperOut
    mode: Literal["paper", "shadow", "live"]
    runtime_status: Literal["online", "stale", "offline", "none"]
    return_7d: str | None = Field(description="Fixed-precision decimal string.")
    return_30d: str | None = Field(description="Fixed-precision decimal string.")
    max_drawdown: str | None = Field(description="Fixed-precision decimal string.")
    aum: str | None = Field(description="Fixed-precision decimal string.")
    share_price: str | None = Field(description="Fixed-precision decimal string.")
    vault_age_seconds: int
    strategy_category: str
    capacity: str = Field(description="Fixed-precision decimal string.")
    capacity_remaining: str | None = Field(
        description="Fixed-precision decimal string, or null when capacity is "
        "unlimited or NAV is unavailable."
    )
    performance_fee_bps: int
    deposits_open: bool
    nav_status: Literal["complete", "unavailable"]
    sparkline: list[str] = Field(
        description="Up to 32 most recent daily share-price closes, ascending, as decimal strings."
    )
    under_review: bool = Field(
        default=False,
        description="True while an admin has flagged this agent's performance "
        "under review (admin control 12a/12b). A card with `under_review=true` "
        "never appears in `items` (the ranked/keyset-paginated set) -- it only "
        "appears in `ExplorePageOut.under_review`, unranked. The private "
        "incident reason is never exposed here -- only on the audit event.",
    )
    under_review_since: datetime | None = Field(
        default=None,
        description="Timestamp the agent was marked under review; null when "
        "`under_review` is false.",
    )


class ExplorePageOut(BaseModel):
    items: list[ExploreAgentCardOut]
    next_cursor: str | None
    as_of: datetime
    under_review: list[ExploreAgentCardOut] = Field(
        default_factory=list,
        description="Agents currently flagged performance-under-review that "
        "match the request's filters. Kept in a separate, unranked section so "
        "they remain publicly discoverable (search/browse) without ever "
        "entering the ranked keyset sequence in `items` -- they carry no rank "
        "or position and are excluded from leaderboard/featured/top-performer "
        "calculations. Not itself keyset-paginated.",
    )


class ExploreStatsOut(BaseModel):
    """Aggregate marketplace statistics across every eligible public agent."""

    agent_count: int
    total_paper_aum: str | None = Field(
        description="Fixed-precision decimal string summed only over "
        "nav_status='complete' vaults; null when every eligible vault is unavailable."
    )
    investor_count: int = Field(
        description="Distinct users holding a positive share balance in any "
        "eligible vault -- never double-counted across vaults."
    )
    trades_24h: int
    unpriced_vault_count: int = Field(
        description="Count of eligible vaults with nav_status='unavailable', "
        "excluded from total_paper_aum."
    )
    as_of: datetime


# --- Phase 5A: public, unauthenticated agent detail --------------------------


class PublicDeveloperRefOut(BaseModel):
    """The public developer identity: never the full wallet address."""

    id: int | None = Field(description="The developer's user id, when one exists yet.")
    display_name: str = Field(
        description="Chosen display name, or a truncated wallet address as a fallback."
    )


class PublicAgentRefOut(BaseModel):
    """The public-safe agent identity fields on the detail projection."""

    id: int
    name: str
    slug: str | None
    ticker: str
    avatar_url: str
    description: str
    strategy_category: str
    created_at: datetime


class PublicRiskSummaryOut(BaseModel):
    """Public-safe risk aggregates.

    Every field is null, never zero, when its underlying data is unavailable
    -- e.g. no completed NAV history yet, or no currently open position.
    """

    max_drawdown: str | None = Field(description="Fixed-precision decimal string.")
    current_drawdown: str | None = Field(description="Fixed-precision decimal string.")
    average_leverage: str | None = Field(description="Fixed-precision decimal string.")
    peak_leverage: str | None = Field(description="Fixed-precision decimal string.")
    largest_position_pct: str | None = Field(
        description="Largest open position's notional as a fraction of net asset "
        "value; null when NAV is unavailable or no position is open."
    )
    market_concentration_pct: str | None = Field(
        description="The single most-exposed market's share of total gross open "
        "exposure; null when no position is open."
    )
    worst_day: str | None = Field(description="Fixed-precision decimal string.")


class PublicDataFreshnessOut(BaseModel):
    latest_nav_at: datetime | None = Field(
        description="Timestamp of the most recent status='complete' NAV snapshot; "
        "null when the vault has never priced."
    )
    nav_status: Literal["complete", "unavailable"]


class PublicAgentDetailOut(BaseModel):
    """The full public projection for one published agent.

    No auth, no owner wallet beyond the public developer identity, no
    investor account data, no API-key/idempotency internals.
    """

    agent: PublicAgentRefOut
    developer: PublicDeveloperRefOut
    mode: Literal["paper", "shadow", "live"]
    runtime_status: Literal["online", "stale", "offline", "none"]
    vault: PublicVaultOut
    performance: VaultPerformanceOut | None = Field(
        description="Null when nav_status is 'unavailable' -- an unpriced vault "
        "must never render fabricated returns."
    )
    risk: PublicRiskSummaryOut
    investor_count: int
    capacity_remaining: str | None = Field(
        description="Fixed-precision decimal string, or null when capacity is "
        "unlimited or NAV is unavailable."
    )
    data_freshness: PublicDataFreshnessOut
    close_only: bool
    risk_state: str = Field(
        description="'normal', or the vault risk state's close_only_reason "
        "('daily_loss'|'drawdown'|'disconnected'|'paused'|'manual') when close-only."
    )
    performance_under_review: bool = Field(
        description="True while an admin has flagged this agent's performance "
        "under review (admin control 12a/12b). Read-only; excludes the agent "
        "from the ranked/explore marketplace set while true. The private "
        "incident reason is never exposed here -- only on the audit event."
    )
    performance_under_review_since: datetime | None = Field(
        description="Timestamp the agent was marked under review; null when "
        "`performance_under_review` is false."
    )


# --- Phase 5A: public agent sub-resources + downsampled performance series ---


class PublicPositionOut(BaseModel):
    """One currently open position, stripped of vault/account identifiers."""

    market: str
    side: str
    size: str = Field(description="Fixed-precision decimal string.")
    entry_price: str = Field(description="Fixed-precision decimal string.")
    mark_price: str = Field(description="Fixed-precision decimal string.")
    unrealized_pnl: str = Field(description="Fixed-precision decimal string.")
    leverage: str = Field(description="Fixed-precision decimal string.")
    liquidation_distance_pct: str | None = Field(
        description="abs(liquidation_price - mark_price) / mark_price as a "
        "fraction; null when no liquidation price is set or mark_price is not "
        "positive."
    )


class PublicPositionPageOut(BaseModel):
    items: list[PublicPositionOut]
    next_cursor: str | None


class PublicTradeOut(BaseModel):
    """One fill, stripped of order/vault identifiers."""

    market: str
    side: str
    size: str = Field(description="Fixed-precision decimal string.")
    price: str = Field(description="Fixed-precision decimal string.")
    fee: str = Field(description="Fixed-precision decimal string.")
    executed_at: datetime


class PublicTradePageOut(BaseModel):
    items: list[PublicTradeOut]
    next_cursor: str | None


class PublicDecisionIntentOut(BaseModel):
    market: str
    side: str
    notional: str | None = Field(
        description="Fixed-precision decimal string; null when the linked "
        "trade intent did not state a notional."
    )


class PublicDecisionOut(BaseModel):
    """A runtime-posted agent decision, joined to its risk outcome.

    ``source`` is a contract-level constant: every decision surfaced here is
    the agent's own self-reported claim (summary/reasoning/evidence), never
    something the risk engine verified. ``risk_outcome``/``rejection_reason_code``
    come from the linked ``RiskDecision`` row when one exists.
    """

    id: int
    created_at: datetime
    source: Literal["agent_reported"] = "agent_reported"
    summary: str
    evidence: list[str] = Field(
        description="Each runtime-submitted evidence entry, canonically "
        "JSON-stringified -- evidence entries carry no fixed schema."
    )
    confidence: str | None = Field(
        default=None, description="Fixed-precision decimal string when set."
    )
    intent: PublicDecisionIntentOut | None = Field(
        description="Null when this decision is not linked to a trade intent."
    )
    risk_outcome: Literal["approved", "rejected"] | None = Field(
        description="Null when not linked to a risk decision."
    )
    rejection_reason_code: str | None = Field(
        description="Set only when risk_outcome is 'rejected'."
    )
    outcome_pnl: str | None = Field(
        default=None,
        description="Always null today: no existing linkage connects a "
        "runtime-posted decision to realized P&L, so this is never fabricated.",
    )


class PublicDecisionPageOut(BaseModel):
    items: list[PublicDecisionOut]
    next_cursor: str | None


class PublicVersionOut(BaseModel):
    """An agent version with no strategy_config/system_prompt internals."""

    version: int
    activated_at: datetime | None
    changelog: str


class PublicVersionPageOut(BaseModel):
    items: list[PublicVersionOut]
    next_cursor: str | None


# --- Phase 5A: public developer directory ------------------------------------


class DeveloperCardOut(BaseModel):
    """One developer directory card.

    Aggregated only from the developer's *public* agents (``published_at``
    set, ``visibility='public'``) -- a private or unpublished agent never
    contributes to any field here, including the counts. ``agent_count``
    includes archived public agents; ``active_agent_count`` counts only the
    non-archived subset that can actually appear in ``/v1/explore/agents``.
    """

    id: int
    display_name: str = Field(
        description="Chosen display name, or a truncated wallet address as a fallback."
    )
    agent_count: int = Field(
        description="Every public agent this developer owns, active and archived."
    )
    active_agent_count: int = Field(
        description="The non-archived subset of agent_count -- eligible for "
        "/v1/explore/agents today."
    )
    combined_paper_aum: str | None = Field(
        description="Fixed-precision decimal string: the sum of aum across "
        "active public agents with nav_status='complete'. Null when there is "
        "no active public agent, or every active agent's NAV is unavailable "
        "-- never a fabricated zero."
    )
    track_record_seconds: int = Field(
        description="Age, in seconds, of the developer's oldest public "
        "agent's vault (active or archived)."
    )
    simulated_fees_earned: str | None = Field(
        description="Fixed-precision decimal string: settled (net of "
        "reversal) developer_fee summed from the fee ledger, across every "
        "public agent this developer owns. Labeled 'simulated' -- paper-only, "
        "nothing is ever paid out. Null only when this developer has zero "
        "public agents (never reachable from a listed card)."
    )


class DeveloperPageOut(BaseModel):
    items: list[DeveloperCardOut]
    next_cursor: str | None


class DeveloperArchivedAgentOut(BaseModel):
    id: int
    name: str
    ticker: str
    archived_at: datetime | None


class DeveloperProfileOut(BaseModel):
    """The developer directory card plus the developer's own agent lists.

    ``repository_url`` is always null today: no user or agent field stores a
    public repository link, so this is never fabricated -- see
    ``public_routes.py`` for why the field is kept (not omitted) on the
    contract.
    """

    id: int
    display_name: str = Field(
        description="Chosen display name, or a truncated wallet address as a fallback."
    )
    agent_count: int
    active_agent_count: int
    combined_paper_aum: str | None = Field(description="Fixed-precision decimal string.")
    track_record_seconds: int
    simulated_fees_earned: str | None = Field(description="Fixed-precision decimal string.")
    agents: list[ExploreAgentCardOut] = Field(
        description="This developer's active (non-archived) public agents, "
        "the same card shape as /v1/explore/agents."
    )
    archived_agents: list[DeveloperArchivedAgentOut]
    repository_url: str | None = Field(
        default=None,
        description="Always null: no public-repository field exists on the "
        "user or agent record today.",
    )
