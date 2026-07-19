"""SQLModel ORM models.

Schema is intentionally portable to PostgreSQL/TimescaleDB. The snapshot tables
(market_snapshots, orderbook_snapshots, trade_flow_snapshots, metric_scores) are
append-only time series and would become hypertables under TimescaleDB.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Index
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Venue(SQLModel, table=True):
    __tablename__ = "venues"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    slug: str = Field(index=True, unique=True)
    type: str = "CEX"  # CEX or DEX
    base_url: str = ""
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)


class Market(SQLModel, table=True):
    __tablename__ = "markets"

    id: Optional[int] = Field(default=None, primary_key=True)
    venue_id: int = Field(foreign_key="venues.id", index=True)
    symbol: str = Field(index=True)
    base_asset: str = ""
    quote_asset: str = ""
    market_type: str = "perp"
    asset_class: str = "crypto"  # crypto | pre_ipo
    margin_asset: str = ""
    contract_type: str = "linear"  # linear or inverse
    is_active: bool = True
    listed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class MarketSnapshot(SQLModel, table=True):
    __tablename__ = "market_snapshots"
    # Composite index for fast "latest per market" lookups.
    __table_args__ = (Index("ix_ms_market_ts", "market_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    market_id: int = Field(foreign_key="markets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    mark_price: Optional[float] = None
    last_price: Optional[float] = None
    index_price: Optional[float] = None
    basis_bps: Optional[float] = None
    funding_rate: Optional[float] = None
    predicted_funding_rate: Optional[float] = None
    funding_interval_hours: Optional[float] = 8.0
    open_interest: Optional[float] = None
    open_interest_usd: Optional[float] = None
    volume_24h: Optional[float] = None
    price_change_24h: Optional[float] = None


class OrderbookSnapshot(SQLModel, table=True):
    __tablename__ = "orderbook_snapshots"
    __table_args__ = (Index("ix_ob_market_ts", "market_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    market_id: int = Field(foreign_key="markets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    best_bid: Optional[float] = None
    best_ask: Optional[float] = None
    bid_size: Optional[float] = None
    ask_size: Optional[float] = None
    spread_bps: Optional[float] = None
    depth_10bps_bid: Optional[float] = None
    depth_10bps_ask: Optional[float] = None
    depth_50bps_bid: Optional[float] = None
    depth_50bps_ask: Optional[float] = None
    orderbook_imbalance: Optional[float] = None


class TradeFlowSnapshot(SQLModel, table=True):
    __tablename__ = "trade_flow_snapshots"

    id: Optional[int] = Field(default=None, primary_key=True)
    market_id: int = Field(foreign_key="markets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    taker_buy_volume: Optional[float] = None
    taker_sell_volume: Optional[float] = None
    volume_delta: Optional[float] = None
    trade_count: Optional[int] = None
    large_trade_count: Optional[int] = None
    buy_sell_imbalance: Optional[float] = None


class MetricScore(SQLModel, table=True):
    __tablename__ = "metric_scores"
    __table_args__ = (Index("ix_sc_market_ts", "market_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    market_id: int = Field(foreign_key="markets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    liquidity_score: Optional[float] = None
    activity_score: Optional[float] = None
    positioning_score: Optional[float] = None
    funding_score: Optional[float] = None
    volatility_score: Optional[float] = None
    structure_score: Optional[float] = None
    risk_score: Optional[float] = None
    quality_score: Optional[float] = None
    interest_score: Optional[float] = None
    status_tags: str = ""  # comma-separated
    explanation: str = ""


class MarketAlert(SQLModel, table=True):
    __tablename__ = "market_alerts"

    id: Optional[int] = Field(default=None, primary_key=True)
    market_id: int = Field(foreign_key="markets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    alert_type: str = ""
    severity: str = "info"  # info | warning | critical
    message: str = ""
    metadata_json: str = "{}"


# ---- Phase 2: observed wallets and forward-only paper vaults ---------------


class TrackedWallet(SQLModel, table=True):
    __tablename__ = "tracked_wallets"
    __table_args__ = (Index("ix_wallet_venue_address", "venue_slug", "address", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    venue_slug: str = Field(index=True)
    address: str = Field(index=True)
    label: str = ""
    is_active: bool = True
    discovery_source: str = ""
    discovery_rank: Optional[int] = None
    last_discovered_at: Optional[datetime] = None
    first_observed_at: datetime = Field(default_factory=utcnow)
    created_at: datetime = Field(default_factory=utcnow)


class WalletSnapshot(SQLModel, table=True):
    __tablename__ = "wallet_snapshots"
    __table_args__ = (Index("ix_wallet_snapshot_wallet_ts", "wallet_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    account_value_usd: float
    net_deposits_usd: Optional[float] = None
    adjusted_equity_usd: Optional[float] = None
    total_notional_usd: float = 0.0
    margin_used_usd: Optional[float] = None
    withdrawable_usd: Optional[float] = None


class WalletCashflow(SQLModel, table=True):
    __tablename__ = "wallet_cashflows"
    __table_args__ = (Index("ix_wallet_cashflow_event", "wallet_id", "event_id", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    timestamp: datetime = Field(index=True)
    event_id: str
    flow_type: str
    amount_usd: float  # positive into the trading account, negative out
    metadata_json: str = "{}"


class WalletPositionSnapshot(SQLModel, table=True):
    __tablename__ = "wallet_position_snapshots"
    __table_args__ = (Index("ix_wallet_position_wallet_coin_ts", "wallet_id", "coin", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    coin: str = Field(index=True)
    signed_size: float
    notional_usd: float
    entry_price: Optional[float] = None
    mark_price: Optional[float] = None
    leverage: Optional[float] = None
    liquidation_price: Optional[float] = None
    unrealized_pnl_usd: Optional[float] = None
    # Time of the most recent source-wallet fill that changed this position.
    # This is distinct from `timestamp`, which is when Purp observed the state.
    source_event_at: Optional[datetime] = Field(default=None, index=True)
    # How completely the visible perp is believed to represent the wallet's
    # directional exposure. Detected same-coin spot hedges reduce this value.
    visibility_confidence: float = 0.75


class WalletFillEvent(SQLModel, table=True):
    """A source-wallet fill with all latency-boundary timestamps preserved."""

    __tablename__ = "wallet_fill_events"
    __table_args__ = (
        Index("ix_wallet_fill_venue_id", "wallet_id", "venue_fill_id", unique=True),
        Index("ix_wallet_fill_wallet_coin_ts", "wallet_id", "coin", "source_event_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    venue_fill_id: str
    coin: str = Field(index=True)
    side: str  # buy | sell
    direction: str = ""
    price: float
    size: float
    start_position: float
    end_position: float
    closed_pnl_usd: float = 0.0
    fee_usd: float = 0.0
    crossed: bool = False
    source_event_at: datetime = Field(index=True)
    ingested_at: datetime = Field(default_factory=utcnow, index=True)
    observed_market_price: Optional[float] = None
    forward_eligible: bool = True
    raw_json: str = "{}"


class WalletTradeEpisode(SQLModel, table=True):
    """One independent open-to-flat/reversal decision, measured as Purp saw it."""

    __tablename__ = "wallet_trade_episodes"
    __table_args__ = (
        Index("ix_wallet_episode_wallet_coin_open", "wallet_id", "coin", "source_open_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    coin: str = Field(index=True)
    side: str  # long | short
    status: str = "open"  # open | completed
    source_open_at: datetime = Field(index=True)
    open_ingested_at: datetime
    decision_at: datetime
    simulated_entry_at: datetime
    source_entry_price: float
    simulated_entry_price: float
    source_close_at: Optional[datetime] = Field(default=None, index=True)
    close_ingested_at: Optional[datetime] = None
    simulated_exit_at: Optional[datetime] = None
    source_exit_price: Optional[float] = None
    simulated_exit_price: Optional[float] = None
    source_return_pct: Optional[float] = None
    copy_return_pct: Optional[float] = None
    copy_alpha_pct: Optional[float] = None
    execution_cost_bps: float = 0.0
    source_open_fill_id: str = ""
    source_close_fill_id: str = ""
    # Snapshot/backfill events are stored for audit but cannot qualify as
    # forward-copy evidence because Purp did not observe them live.
    forward_eligible: bool = True


class WalletScore(SQLModel, table=True):
    __tablename__ = "wallet_scores"
    __table_args__ = (Index("ix_wallet_score_wallet_ts", "wallet_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    observations: int = 0
    return_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    consistency_score: Optional[float] = None
    risk_adjusted_score: Optional[float] = None
    longevity_days: float = 0.0
    completed_episodes: int = 0
    active_days: int = 0
    assets_traded: int = 0
    trader_quality_score: float = 0.0
    copyability_score: float = 0.0
    copy_alpha_lcb_pct: Optional[float] = None
    score_confidence: float = 0.0
    skill_score: float = 0.0
    eligible: bool = False
    reason: str = ""


class WalletCohort(SQLModel, table=True):
    __tablename__ = "wallet_cohorts"

    id: Optional[int] = Field(default=None, primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    description: str = ""
    min_skill_score: float = 50.0
    min_observations: int = 24
    min_trade_episodes: int = 20
    min_active_days: int = 14
    created_at: datetime = Field(default_factory=utcnow)


class WalletCoinScore(SQLModel, table=True):
    """Coin-specialist copyability score with Bayesian small-sample shrinkage."""

    __tablename__ = "wallet_coin_scores"
    __table_args__ = (Index("ix_wallet_coin_score_ts", "wallet_id", "coin", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    coin: str = Field(index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    completed_episodes: int = 0
    active_days: int = 0
    copy_return_pct: Optional[float] = None
    directional_accuracy: Optional[float] = None
    copy_alpha_lcb_pct: Optional[float] = None
    copyability_score: float = 0.0
    score_confidence: float = 0.0
    eligible: bool = False
    reason: str = ""


class WalletCohortMember(SQLModel, table=True):
    __tablename__ = "wallet_cohort_members"
    __table_args__ = (Index("ix_cohort_wallet", "cohort_id", "wallet_id", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    cohort_id: int = Field(foreign_key="wallet_cohorts.id", index=True)
    wallet_id: int = Field(foreign_key="tracked_wallets.id", index=True)
    enabled: bool = True
    added_at: datetime = Field(default_factory=utcnow)


class PaperVault(SQLModel, table=True):
    __tablename__ = "paper_vaults"

    id: Optional[int] = Field(default=None, primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    coin: str = Field(index=True)
    cohort_id: int = Field(foreign_key="wallet_cohorts.id", index=True)
    entry_threshold: float = 0.12
    exit_threshold: float = 0.08
    min_effective_voices: float = 3.0
    created_at: datetime = Field(default_factory=utcnow)


class PaperVaultSnapshot(SQLModel, table=True):
    __tablename__ = "paper_vault_snapshots"
    __table_args__ = (Index("ix_paper_vault_ts", "vault_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    vault_id: int = Field(foreign_key="paper_vaults.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    price: float
    raw_verdict: float
    target_allocation: float
    effective_voices: float
    contributing_wallets: int
    independent_clusters: float = 0.0
    confidence_low: float = 0.0
    confidence_high: float = 0.0
    data_coverage: float = 0.0
    visibility_confidence: float = 0.0
    signal_age_seconds: Optional[float] = None
    expected_cost_bps: float = 0.0
    signal_reason: str = ""
    model_version: str = "vault-signal-v2.0"
    nav: float = 100.0
    hold_nav: float = 100.0
    turnover: float = 0.0
    gross_nav: float = 100.0
    funding_cost_usd: float = 0.0
    execution_cost_usd: float = 0.0
    cost_model: str = "frictionless"
    paper: bool = True


# ---- Phase 3: guarded user-owned execution control plane -------------------


class AgentTradingAccount(SQLModel, table=True):
    __tablename__ = "agent_trading_accounts"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    venue_slug: str = Field(index=True)
    owner_address: str = Field(index=True)
    agent_address: str = ""
    key_ref: str  # environment variable name only; never secret material
    venue_account_index: Optional[int] = None
    venue_api_key_index: Optional[int] = None
    status: str = "active"
    kill_switch: bool = False
    max_notional_usd: float
    max_leverage: float = 3.0
    max_daily_loss_usd: float
    builder_address: str = ""
    builder_fee_tenths_bps: int = 0
    integrator_account_index: Optional[int] = None
    integrator_taker_fee: int = 0
    integrator_maker_fee: int = 0
    created_at: datetime = Field(default_factory=utcnow)


class ExecutionIntent(SQLModel, table=True):
    __tablename__ = "execution_intents"
    __table_args__ = (Index("ix_execution_idempotency", "account_id", "idempotency_key", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    account_id: int = Field(foreign_key="agent_trading_accounts.id", index=True)
    idempotency_key: str
    plan_id: str
    market_id: str
    coin: str
    side: str
    notional_usd: float
    base_size: Optional[float] = None
    limit_price: Optional[float] = None
    leverage: float = 1.0
    reduce_only: bool = False
    status: str = "created"
    venue_order_id: str = ""
    filled_size: float = 0.0
    average_fill_price: Optional[float] = None
    fees_usd: float = 0.0
    last_synced_at: Optional[datetime] = None
    response_json: str = "{}"
    error: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class ExecutionFill(SQLModel, table=True):
    __tablename__ = "execution_fills"
    __table_args__ = (Index("ix_execution_fill_event", "account_id", "venue_fill_id", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    intent_id: int = Field(foreign_key="execution_intents.id", index=True)
    account_id: int = Field(foreign_key="agent_trading_accounts.id", index=True)
    venue_fill_id: str
    venue_order_id: str = Field(index=True)
    coin: str = Field(index=True)
    side: str
    size: float
    price: float
    fee_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    timestamp: datetime = Field(index=True)
    raw_json: str = "{}"


class PositionReconciliation(SQLModel, table=True):
    __tablename__ = "position_reconciliations"

    id: Optional[int] = Field(default=None, primary_key=True)
    account_id: int = Field(foreign_key="agent_trading_accounts.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    account_value_usd: float = 0.0
    total_notional_usd: float = 0.0
    position_count: int = 0
    drift_status: str = "unknown"
    details_json: str = "{}"


# ---- Wallet authentication, authorization, and immutable audit trail -------


class AuthNonce(SQLModel, table=True):
    __tablename__ = "auth_nonces"

    id: Optional[int] = Field(default=None, primary_key=True)
    address: str = Field(index=True)
    nonce_hash: str = Field(index=True, unique=True)
    message: str
    expires_at: datetime = Field(index=True)
    used_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow)


class UserSession(SQLModel, table=True):
    __tablename__ = "user_sessions"

    id: Optional[int] = Field(default=None, primary_key=True)
    address: str = Field(index=True)
    token_hash: str = Field(index=True, unique=True)
    scopes: str = "account:read,account:trade"
    expires_at: datetime = Field(index=True)
    revoked_at: Optional[datetime] = None
    last_seen_at: datetime = Field(default_factory=utcnow)
    created_at: datetime = Field(default_factory=utcnow)


class AuditEvent(SQLModel, table=True):
    __tablename__ = "audit_events"

    id: Optional[int] = Field(default=None, primary_key=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    actor_address: str = Field(default="", index=True)
    action: str = Field(index=True)
    resource_type: str = ""
    resource_id: str = ""
    outcome: str = "success"
    request_id: str = ""
    metadata_json: str = "{}"


# ---- Phase 4: strategy marketplace and transparent fees --------------------


class StrategyListing(SQLModel, table=True):
    __tablename__ = "strategy_listings"

    id: Optional[int] = Field(default=None, primary_key=True)
    slug: str = Field(index=True, unique=True)
    name: str
    description: str = ""
    paper_vault_id: int = Field(foreign_key="paper_vaults.id", index=True)
    status: str = "paper"  # paper | guarded_live | paused | closed
    risk_tier: str = "balanced"
    management_fee_bps_annual: float = 0.0
    performance_fee_bps: float = 1000.0
    execution_fee_bps: float = 0.0
    minimum_allocation_usd: float = 100.0
    capacity_usd: Optional[float] = None
    featured: bool = False
    created_at: datetime = Field(default_factory=utcnow)


class StrategyFeeAccrual(SQLModel, table=True):
    __tablename__ = "strategy_fee_accruals"
    __table_args__ = (Index("ix_strategy_fee_ts", "strategy_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    strategy_id: int = Field(foreign_key="strategy_listings.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    fee_type: str  # execution | performance | management | referral
    basis_usd: float
    rate_bps: float
    amount_usd: float
    venue: str = ""
    reference: str = ""
