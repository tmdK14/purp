"""Pydantic contracts for the versioned V1 API."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .compatibility import CompatibilityStatus
from .domain import AgentStatus, VaultStatus
from .feature_flags import FeatureFlag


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
    runtime_protocol_version: str = Field(default="1.0", max_length=40)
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


class HeartbeatOut(BaseModel):
    next_heartbeat_seconds: int
    server_time: datetime
    deployment_state: str
    state_version: int
    close_only: bool
    must_stop: bool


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
