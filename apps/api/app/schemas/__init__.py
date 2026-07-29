"""Pydantic response schemas for the API layer."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class VenueOut(BaseModel):
    id: int
    name: str
    slug: str
    type: str
    is_active: bool


class MarketTopRow(BaseModel):
    rank: int
    market_id: str  # "binance:SOLUSDT" style id
    db_id: int
    symbol: str
    venue: str
    venue_slug: str
    venue_type: str
    base_asset: str
    quote_asset: str
    asset_class: str = "crypto"
    quality_score: Optional[float]
    interest_score: Optional[float]
    price: Optional[float]
    price_change_24h: Optional[float]
    volume_24h: Optional[float]
    open_interest: Optional[float]
    open_interest_usd: Optional[float]
    oi_change_pct: Optional[float]
    funding_rate: Optional[float]
    annualized_funding: Optional[float]
    spread_bps: Optional[float]
    basis_bps: Optional[float]
    age_seconds: Optional[float] = None
    stale: bool = False
    status_tags: list[str]
    reason: str


class MetricPill(BaseModel):
    label: str
    value: str


class OpportunityCard(BaseModel):
    rank: int
    market_id: str
    symbol: str
    base_asset: str
    venue: str
    venue_slug: str
    asset_class: str = "crypto"
    price: Optional[float]
    # Dense-table metrics (mirror the screener row so the feed can render a
    # full Dexscreener-style table, not just summary cards).
    price_change_24h: Optional[float] = None
    # Short-horizon price move over the change window (Movers signal).
    price_change_window: Optional[float] = None
    volume_24h: Optional[float] = None
    open_interest_usd: Optional[float] = None
    oi_change_pct: Optional[float] = None
    funding_rate: Optional[float] = None
    annualized_funding: Optional[float] = None
    spread_bps: Optional[float] = None
    quality_score: Optional[float]
    interest_score: Optional[float]
    risk_score: Optional[float]
    age_seconds: Optional[float] = None
    stale: bool = False
    risk_level: str
    main_reason: str
    risk_summary: str
    metric_pills: list[MetricPill]
    tags: list[str]


class RegimeSummary(BaseModel):
    markets_scanned: int
    hot: int
    crowded_longs: int
    crowded_shorts: int
    thin_liquidity: int
    oi_expansion: int


class MarketDetail(BaseModel):
    db_id: int
    market_id: str
    symbol: str
    venue: str
    venue_slug: str
    base_asset: str
    quote_asset: str
    contract_type: str
    quality_score: Optional[float]
    interest_score: Optional[float]
    explanation: str
    status_tags: list[str]
    latest_snapshot: Optional[dict]
    latest_orderbook: Optional[dict]
    latest_scores: Optional[dict]


class TimeSeriesPoint(BaseModel):
    timestamp: datetime
    value: Optional[float]


class AlertOut(BaseModel):
    id: int
    market_id: int
    symbol: str
    venue: str
    timestamp: datetime
    alert_type: str
    severity: str
    message: str


class VenueExecutionOption(BaseModel):
    rank: int
    market_id: str
    venue: str
    venue_slug: str
    symbol: str
    execution_score: Optional[float]
    quality_score: Optional[float]
    interest_score: Optional[float]
    spread_bps: Optional[float]
    funding_rate: Optional[float]
    annualized_funding: Optional[float]
    open_interest_usd: Optional[float]
    volume_24h: Optional[float]
    basis_bps: Optional[float]
    risk_level: str
    stale: bool = False
    # Low confidence = score rests on thin/stale/single-venue data; UI warns
    # "verify before routing" rather than presenting the number as authoritative.
    low_confidence: bool = False
    confidence_note: str = ""
    # trade_url is the deep link when known, else the venue home, else None.
    trade_url: Optional[str]
    is_deep_link: bool = False
    reason: str


class VenueComparisonResponse(BaseModel):
    base_asset: str
    selected_market_id: Optional[str]
    best_market_id: Optional[str]
    best_venue: Optional[str]
    summary: str
    venues: list[VenueExecutionOption]


class BestVenueEntry(BaseModel):
    base_asset: str
    market_id: str
    venue: str
    venue_slug: str
    symbol: str
    execution_score: Optional[float]
    venue_count: int
    low_confidence: bool = False
    confidence_note: str = ""
    trade_url: Optional[str]
    is_deep_link: bool = False


class AssetVenuesResponse(BaseModel):
    base_asset: str
    venue_count: int
    venues: list[VenueExecutionOption]


class ExecutionPreviewResponse(BaseModel):
    market_id: str
    symbol: str
    venue: str
    execution_score: Optional[float]
    risk_level: str
    stale: bool = False
    low_confidence: bool = False
    confidence_note: str = ""
    estimated_slippage_note: str
    funding_note: str
    liquidity_note: str
    crowding_note: str
    warnings: list[str]
    trade_url: Optional[str]
    is_deep_link: bool = False


class TradeLinkResponse(BaseModel):
    market_id: str
    venue: str
    venue_slug: str
    symbol: str
    trade_url: Optional[str]
    is_deep_link: bool = False
    venue_home: Optional[str]


class OrderPreviewRequest(BaseModel):
    """Hypothetical order to estimate. No order is placed; nothing is stored."""

    side: str  # "long" | "short" (descriptive label, not advice)
    size_usd: Optional[float] = None
    size_base: Optional[float] = None
    leverage: float = 1.0
    holding_hours: float = 8.0


class SlippageEstimate(BaseModel):
    slippage_bps: Optional[float]
    slippage_usd: Optional[float]
    beyond_book: bool = False
    basis: str


class FundingEstimate(BaseModel):
    cost_usd: Optional[float]
    annualized_funding: Optional[float]
    holding_hours: float
    basis: str


class LiquidationEstimate(BaseModel):
    liquidation_price: Optional[float]
    distance_pct: Optional[float]
    basis: str


class OpenInterestContext(BaseModel):
    notional_vs_oi_pct: Optional[float]
    basis: str


class OrderPreviewResponse(BaseModel):
    market_id: str
    symbol: str
    venue: str
    side: str
    leverage: float
    holding_hours: float
    reference_price: Optional[float]
    notional_usd: float
    base_size: Optional[float]
    margin_required_usd: float
    estimated_entry_price: Optional[float]
    slippage: SlippageEstimate
    funding: FundingEstimate
    liquidation: LiquidationEstimate
    open_interest_context: OpenInterestContext
    execution_score: Optional[float]
    risk_level: str
    stale: bool = False
    low_confidence: bool = False
    confidence_note: str = ""
    warnings: list[str]
    disclaimer: str
    trade_url: Optional[str]
    is_deep_link: bool = False


# ---- Phase 1: stable contracts for autonomous clients -----------------------


class AgentCapabilitiesResponse(BaseModel):
    api_version: str
    mode: str
    live_execution: bool
    capabilities: list[str]
    safety_invariants: list[str]
    endpoints: dict[str, str]


class AgentMarketContext(BaseModel):
    rank: int
    market_id: str
    base_asset: str
    symbol: str
    venue: str
    venue_slug: str
    price: Optional[float]
    quality_score: Optional[float]
    interest_score: Optional[float]
    risk_score: Optional[float]
    execution_score: Optional[float]
    risk_level: str
    stale: bool = False
    low_confidence: bool = False
    confidence_note: str = ""
    main_reason: str
    risk_summary: str
    warnings: list[str]


class AgentPlanRequest(BaseModel):
    """Capital and policy supplied by an autonomous client; no order is placed."""

    side: str
    account_equity_usd: float = Field(gt=0)
    signal_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    requested_leverage: float = Field(default=1.0, ge=1.0, le=100.0)
    max_leverage: float = Field(default=3.0, ge=1.0, le=100.0)
    max_position_pct: float = Field(default=0.10, gt=0.0, le=1.0)
    risk_budget_pct: float = Field(default=0.01, gt=0.0, le=0.25)
    stop_distance_pct: float = Field(default=0.05, gt=0.0, le=1.0)
    holding_hours: float = Field(default=8.0, gt=0.0, le=8760.0)
    max_slippage_bps: float = Field(default=30.0, gt=0.0, le=10000.0)
    max_abs_annualized_funding: float = Field(default=1.0, ge=0.0)
    min_execution_score: float = Field(default=40.0, ge=0.0, le=100.0)
    require_fresh: bool = True
    reject_low_confidence: bool = True


class AgentSizing(BaseModel):
    account_equity_usd: float
    confidence_multiplier: float
    position_cap_usd: float
    risk_cap_usd: float
    proposed_notional_usd: float
    proposed_margin_usd: float
    requested_leverage: float
    binding_constraint: str


class AgentPolicyCheck(BaseModel):
    name: str
    passed: bool
    observed: Optional[str] = None
    limit: Optional[str] = None
    reason: str


class AgentMonitorSpec(BaseModel):
    market_id: str
    target_notional_usd: float
    max_loss_usd: float
    max_data_age_seconds: float
    max_slippage_bps: float
    max_abs_annualized_funding: float
    reevaluate_on: list[str]


class AgentPlanResponse(BaseModel):
    plan_id: str
    created_at: datetime
    market_id: str
    side: str
    status: str
    approved: bool
    sizing: AgentSizing
    preview: OrderPreviewResponse
    checks: list[AgentPolicyCheck]
    blocking_reasons: list[str]
    warnings: list[str]
    monitor: AgentMonitorSpec
    execution: dict


# ---- Phase 2: wallet intelligence and paper vaults -------------------------


class WalletPositionObservation(BaseModel):
    coin: str
    signed_size: float
    notional_usd: float = Field(ge=0)
    entry_price: Optional[float] = None
    mark_price: Optional[float] = None
    leverage: Optional[float] = None
    liquidation_price: Optional[float] = None
    unrealized_pnl_usd: Optional[float] = None
    source_event_at: Optional[datetime] = None
    visibility_confidence: float = Field(default=0.75, ge=0.0, le=1.0)


class WalletObservationRequest(BaseModel):
    venue_slug: str = "hyperliquid"
    address: str
    label: str = ""
    account_value_usd: float = Field(gt=0)
    net_deposits_usd: Optional[float] = None
    total_notional_usd: float = Field(default=0, ge=0)
    margin_used_usd: Optional[float] = None
    withdrawable_usd: Optional[float] = None
    positions: list[WalletPositionObservation] = Field(default_factory=list)
    observed_at: Optional[datetime] = None


class WalletLeaderboardEntry(BaseModel):
    wallet_id: int
    venue_slug: str
    address: str
    label: str
    observations: int
    return_pct: Optional[float]
    max_drawdown_pct: Optional[float]
    consistency_score: Optional[float]
    risk_adjusted_score: Optional[float]
    longevity_days: float
    completed_episodes: int
    active_days: int
    assets_traded: int
    trader_quality_score: float
    copyability_score: float
    copy_alpha_lcb_pct: Optional[float]
    score_confidence: float
    skill_score: float
    eligible: bool
    reason: str


class CohortCreateRequest(BaseModel):
    slug: str
    name: str
    description: str = ""
    wallet_ids: list[int]
    min_skill_score: float = Field(default=50.0, ge=0, le=100)
    min_observations: int = Field(default=24, ge=2)


class PaperVaultCreateRequest(BaseModel):
    slug: str
    name: str
    coin: str
    cohort_id: int
    entry_threshold: float = Field(default=0.12, ge=0, le=1)
    exit_threshold: float = Field(default=0.08, ge=0, le=1)
    min_effective_voices: float = Field(default=3.0, ge=1)


class PaperVaultTickRequest(BaseModel):
    price: float = Field(gt=0)
    observed_at: Optional[datetime] = None


class PaperVaultOut(BaseModel):
    id: int
    slug: str
    name: str
    coin: str
    cohort_id: int
    created_at: datetime
    latest: Optional[dict] = None


# ---- Phase 3: guarded execution -------------------------------------------


class TradingAccountCreateRequest(BaseModel):
    name: str
    venue_slug: str = "hyperliquid"
    owner_address: str
    agent_address: str = ""
    key_ref: str
    venue_account_index: Optional[int] = Field(default=None, ge=0)
    venue_api_key_index: Optional[int] = Field(default=None, ge=0, le=254)
    max_notional_usd: float = Field(gt=0)
    max_leverage: float = Field(default=3.0, ge=1, le=100)
    max_daily_loss_usd: float = Field(gt=0)
    builder_address: str = ""
    builder_fee_tenths_bps: int = Field(default=0, ge=0, le=1000)
    integrator_account_index: Optional[int] = Field(default=None, ge=0)
    integrator_taker_fee: int = Field(default=0, ge=0, le=255)
    integrator_maker_fee: int = Field(default=0, ge=0, le=255)


class TradingAccountOut(BaseModel):
    id: int
    name: str
    venue_slug: str
    owner_address: str
    agent_address: str
    key_ref: str
    venue_account_index: Optional[int]
    venue_api_key_index: Optional[int]
    status: str
    kill_switch: bool
    max_notional_usd: float
    max_leverage: float
    max_daily_loss_usd: float
    builder_address: str
    builder_fee_tenths_bps: int
    integrator_account_index: Optional[int]
    integrator_taker_fee: int
    integrator_maker_fee: int
    live_execution_enabled: bool


class ExecutePlanRequest(BaseModel):
    idempotency_key: str = Field(min_length=8, max_length=128)
    market_id: str
    policy: AgentPlanRequest
    reduce_only: bool = False


class ExecutionIntentOut(BaseModel):
    id: int
    account_id: int
    idempotency_key: str
    plan_id: str
    market_id: str
    coin: str
    side: str
    notional_usd: float
    base_size: Optional[float]
    limit_price: Optional[float]
    leverage: float
    reduce_only: bool
    status: str
    venue_order_id: str
    filled_size: float
    average_fill_price: Optional[float]
    fees_usd: float
    last_synced_at: Optional[datetime]
    error: str
    created_at: datetime


class ExecutionFillOut(BaseModel):
    id: int
    intent_id: int
    account_id: int
    venue_fill_id: str
    venue_order_id: str
    coin: str
    side: str
    size: float
    price: float
    fee_usd: float
    realized_pnl_usd: float
    timestamp: datetime


class KillSwitchRequest(BaseModel):
    enabled: bool


class ReconciliationOut(BaseModel):
    id: int
    account_id: int
    timestamp: datetime
    account_value_usd: float
    total_notional_usd: float
    position_count: int
    drift_status: str
    details: dict


class AuthNonceRequest(BaseModel):
    address: str


class AuthNonceOut(BaseModel):
    nonce: str
    message: str
    expires_at: datetime


class AuthVerifyRequest(BaseModel):
    address: str
    nonce: str
    signature: str


class PrivyExchangeRequest(BaseModel):
    address: str
    nonce: str
    signature: str


class AuthSessionOut(BaseModel):
    token: str
    address: str
    scopes: list[str]
    expires_at: datetime


class AuthMeOut(BaseModel):
    address: str
    scopes: list[str]
    expires_at: datetime


# ---- Phase 4: marketplace --------------------------------------------------


class StrategyListingCreateRequest(BaseModel):
    slug: str
    name: str
    description: str = ""
    paper_vault_id: int
    status: str = "paper"
    risk_tier: str = "balanced"
    management_fee_bps_annual: float = Field(default=0, ge=0)
    performance_fee_bps: float = Field(default=1000, ge=0, le=10000)
    execution_fee_bps: float = Field(default=0, ge=0, le=1000)
    minimum_allocation_usd: float = Field(default=100, ge=0)
    capacity_usd: Optional[float] = Field(default=None, gt=0)
    featured: bool = False


class StrategyFeeRequest(BaseModel):
    fee_type: str
    basis_usd: float = Field(ge=0)
    rate_bps: float = Field(ge=0, le=10000)
    venue: str = ""
    reference: str = ""


class StrategyMarketplaceOut(BaseModel):
    strategy_id: int
    slug: str
    name: str
    description: str
    status: str
    paper: bool
    risk_tier: str
    coin: str
    track_days: float
    observations: int
    nav: Optional[float]
    return_pct: float
    gross_return_pct: float
    hold_return_pct: float
    vs_hold_pct: float
    max_drawdown_pct: float
    turnover: float
    current_allocation: float
    effective_voices: float
    # The bar effective_voices must clear for the vault to hold anything at all;
    # without it the voice count on its own does not say whether it acted.
    min_effective_voices: float
    contributing_wallets: int
    independent_clusters: float
    confidence_low: float
    confidence_high: float
    data_coverage: float
    visibility_confidence: float
    signal_age_seconds: Optional[float]
    expected_cost_bps: float
    signal_reason: str
    model_version: str
    fees: dict
    modeled_costs: dict
    minimum_allocation_usd: float
    capacity_usd: Optional[float]
    featured: bool
    disclaimer: str


class StrategyHistoryPoint(BaseModel):
    timestamp: datetime
    price: float
    raw_verdict: float
    target_allocation: float
    effective_voices: float
    contributing_wallets: int
    independent_clusters: float
    confidence_low: float
    confidence_high: float
    data_coverage: float
    visibility_confidence: float
    signal_age_seconds: Optional[float]
    expected_cost_bps: float
    signal_reason: str
    model_version: str
    nav: float
    gross_nav: float
    hold_nav: float
    turnover: float
    funding_cost_usd: float
    execution_cost_usd: float


class StrategyDriver(BaseModel):
    wallet_id: int
    address: str
    label: str
    side: str
    notional_usd: float
    account_value_usd: float
    conviction: float
    skill_score: float
    copyability_score: float
    score_confidence: float
    visibility_confidence: float
    leverage_safety: float
    cluster_id: str


class StrategyTrade(BaseModel):
    """One allocation change, derived from consecutive snapshots. Newest first."""
    timestamp: datetime
    action: str  # open | add | trim | flip | close
    side: str  # buy | sell — the direction of the paper order, not the resulting side
    price: float
    delta_allocation: float
    from_allocation: float
    to_allocation: float
    notional_usd: float
    nav: float
    entry_price: Optional[float]
    realized_pnl_usd: float
    execution_cost_usd: float
    effective_voices: float
    contributing_wallets: int


class StrategyDetailOut(BaseModel):
    strategy: StrategyMarketplaceOut
    history: list[StrategyHistoryPoint]
    trades: list[StrategyTrade]
    drivers: list[StrategyDriver]


class CandlePoint(BaseModel):
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float


class StrategyCandlesOut(BaseModel):
    coin: str
    interval: str
    # "hyperliquid" when real OHLC was fetched, "snapshot" when we fell back to
    # our own recorded tick prices for a coin Hyperliquid doesn't list.
    source: str
    candles: list[CandlePoint]


class CollectResult(BaseModel):
    ok: bool
    venues: list[str]
    markets_seen: int
    snapshots_written: int
    scored: int
    errors: list[str]
    duration_seconds: float
