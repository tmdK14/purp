"""SQLModel ORM models.

Schema is intentionally portable to PostgreSQL/TimescaleDB. The snapshot tables
(market_snapshots, orderbook_snapshots, trade_flow_snapshots, metric_scores) are
append-only time series and would become hypertables under TimescaleDB.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import JSON, CheckConstraint, Column, Index, UniqueConstraint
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
    # Phase 6 WS2: an admin kill switch, independent of ``is_active`` (which
    # reflects venue-reported listing status, not an operator decision).
    admin_disabled: bool = False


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
    # Plan 5 hardened EIP-191 challenge binding.
    domain: str = Field(default="")
    origin: str = Field(default="")
    action: str = Field(default="sign-in")
    issued_at: Optional[datetime] = Field(default=None)
    content_hash: str = Field(default="", index=True)
    session_ref: Optional[str] = Field(default=None)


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


class PrivyIdentity(SQLModel, table=True):
    """Binds one Privy DID (``privy_user_id``) to one primary EVM wallet.

    Additive V1 hybrid-login table: it does not touch ``owner_address``,
    ``user_sessions``, or ``auth_nonces``. ``primary_wallet_address`` is stored
    normalized lowercase (``0x`` + 40 hex); the migration adds a PostgreSQL CHECK
    backstop while SQLite relies on application-level ``normalize_address``.
    """

    __tablename__ = "privy_identities"

    privy_user_id: str = Field(primary_key=True)
    primary_wallet_address: str = Field(unique=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_verified_at: datetime = Field(default_factory=utcnow)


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
    actor_type: str = "user"
    actor_id: str = ""
    before: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    after: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    ip_address: str = ""
    user_agent: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class PrivyAuthIdentity(SQLModel, table=True):
    """Authentication-identity binding: one Privy user (DID) <-> one primary EVM
    wallet, scoped per deployment ``environment`` (Plan 6A hybrid login).

    Additive and isolated: it does NOT touch ``auth_nonces``, ``user_sessions``,
    the wallet-binding identity tables, or the agent-custody table
    ``agent_privy_wallets`` (a DISTINCT concept -- agent execution wallets, not
    login identities). It stores NO access/identity/refresh tokens, NO wallet
    signatures, NO OTPs, NO Privy secrets, and NO private keys -- only the DID,
    the normalized-lowercase primary wallet, an optional Privy session id, and
    lifecycle timestamps. ``primary_wallet_address`` is stored normalized
    lowercase (``0x`` + 40 hex); the migration adds a PostgreSQL CHECK backstop.

    Uniqueness is environment-scoped so a binding never leaks across environments,
    and neither a wallet nor a DID can be silently rebound to another counterpart.
    """

    __tablename__ = "privy_auth_identities"
    __table_args__ = (
        UniqueConstraint(
            "environment", "privy_user_id", name="uq_privy_auth_identity_env_did"
        ),
        UniqueConstraint(
            "environment", "primary_wallet_address", name="uq_privy_auth_identity_env_wallet"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    privy_user_id: str = Field(index=True)
    primary_wallet_address: str = Field(index=True)
    privy_session_id: Optional[str] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_verified_at: datetime = Field(default_factory=utcnow)
    disabled_at: Optional[datetime] = Field(default=None)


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


# ---- Phase 5: Agent Launchpad -----------------------------------------------
#
# A user describes a goal in natural language; the system interprets it into a
# versioned profile, proposes candidate strategies ("routes"), compiles each into
# a typed spec, and tests them. Nothing here executes — the runtime and the
# agent-to-agent network land in later phases.
#
# Two invariants shape these tables:
#   1. Interpretation is versioned, never edited. AgentProfileVersion and
#      AgentRouteVersion are append-only, so an approved deployment can always
#      name the exact bytes it was approved against.
#   2. Ingested content is data, never instruction. AgentSource stores provenance
#      (origin, hash, retrieval and publication time) alongside the extracted
#      text precisely so a decision can be traced back to something a user can
#      open and check.


class StrategyAgent(SQLModel, table=True):
    """A user-owned agent identity and its lifecycle position."""

    __tablename__ = "strategy_agents"
    __table_args__ = (
        Index("ix_agent_owner_created", "owner_address", "created_at"),
        Index("ix_agent_status_published", "status", "published_at"),
        # Public marketplace listing lookups filter on visibility='public'.
        Index("ix_agent_visibility", "visibility"),
        CheckConstraint(
            "status IN ('draft','profiling','routing','testing','ready','live','restricted_live','paused','failed','archived')",
            name="ck_strategy_agent_status",
        ),
        # Plan 7 Phase 2: visibility is a closed set (marketplace public/private/
        # unlisted), not a free string, so a typo can never hide or leak an agent.
        CheckConstraint(
            "visibility IN ('public','private','unlisted')",
            name="ck_strategy_agent_visibility",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    owner_address: str = Field(index=True)
    owner_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    owner_wallet_address: str = Field(default="", index=True)
    name: str = "Untitled agent"
    slug: Optional[str] = Field(default=None, index=True, unique=True)
    ticker: str = ""
    description: str = ""
    avatar_url: str = ""
    # The user's original words, preserved verbatim. Every downstream profile is
    # an interpretation of this, and interpretations get revised — so the source
    # of truth for "what did they actually ask for" must not be overwritten.
    goal_text: str = ""
    # draft | profiling | routing | testing | ready | live | restricted_live | paused | failed | archived
    status: str = Field(default="draft", index=True)
    status_reason: str = ""
    visibility: str = "private"
    # Logical references. The owned rows point back to the agent with enforced
    # FKs; duplicating those FKs here would create circular DDL dependencies.
    current_version_id: Optional[int] = None
    vault_id: Optional[int] = None
    active_profile_version_id: Optional[int] = None
    approved_route_version_id: Optional[int] = None
    archived_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
    updated_at: datetime = Field(default_factory=utcnow)
    # Phase 6 WS2: set when an admin flags this agent's performance for
    # review; cleared when the review concludes. Distinct from ``status``
    # because a flagged agent keeps trading while under review.
    performance_under_review_at: Optional[datetime] = None


class AgentProfileVersion(SQLModel, table=True):
    """One immutable interpretation of the goal, in plain language plus fields."""

    __tablename__ = "agent_profile_versions"
    __table_args__ = (Index("ix_profile_agent_version", "agent_id", "version", unique=True),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    version: int = 1
    name: str = ""
    goal_summary: str = ""
    markets_json: str = "[]"
    venues_json: str = "[]"
    time_horizon: str = ""
    trading_style: str = ""
    risk_posture: str = ""
    operating_frequency: str = ""
    data_sources_json: str = "[]"
    capabilities_json: str = "[]"
    # Stated plainly and surfaced in the UI. A profile that silently drops an
    # unsupported instruction is worse than one that admits the gap.
    limitations_json: str = "[]"
    missing_info_json: str = "[]"
    # The user-facing controls (risk level, leverage cap, daily loss limit, ...)
    # as they stood for this version. Hard limits are enforced by the runtime, not
    # by the model that proposed them.
    controls_json: str = "{}"
    created_by: str = "ai"  # ai | user
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AgentSource(SQLModel, table=True):
    """A normalized evidence object: where a fact came from and when."""

    __tablename__ = "agent_sources"
    __table_args__ = (
        Index("ix_source_agent_created", "agent_id", "created_at"),
        # The same URL or file attached twice is one source, not two. Re-adding it
        # refreshes the existing record rather than splitting its provenance.
        Index("ix_source_agent_hash", "agent_id", "content_hash", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    # text | csv | json | pdf | document | url | wallet | market | funding | news | agent
    source_type: str = Field(index=True)
    provider: str = ""
    title: str = ""
    canonical_url: str = ""
    retrieved_at: datetime = Field(default_factory=utcnow, index=True)
    published_at: Optional[datetime] = None
    event_at: Optional[datetime] = None
    content_hash: str = Field(index=True)
    # Object-storage key once uploads move off the database; empty while the
    # extracted text is small enough to live inline.
    raw_record_reference: str = ""
    extracted_text: str = ""
    normalized_json: str = "{}"
    parser_version: str = ""
    parse_status: str = "ok"  # ok | partial | failed | unsupported
    parse_error: str = ""
    freshness_status: str = "fresh"  # fresh | aging | stale | unknown
    access_scope: str = "private"  # private | public
    byte_size: int = 0
    created_at: datetime = Field(default_factory=utcnow)


class AgentRoute(SQLModel, table=True):
    """A candidate method for achieving the goal; versions hold the actual spec."""

    __tablename__ = "agent_routes"
    __table_args__ = (Index("ix_route_agent_created", "agent_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    label: str = ""  # "Route A"
    thesis: str = ""
    status: str = Field(default="proposed", index=True)  # proposed | selected | rejected
    # Set when this route was produced by combining or revising others, so the
    # Route Lab can show provenance rather than three routes from nowhere.
    derived_from_route_id: Optional[int] = None
    derivation: str = ""
    latest_version_id: Optional[int] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AgentRouteVersion(SQLModel, table=True):
    """An immutable compiled strategy specification.

    `spec_hash` is what a deployment approves. Any material change produces a new
    row — a running agent can never have its rules edited underneath it.
    """

    __tablename__ = "agent_route_versions"
    __table_args__ = (
        Index("ix_route_version_route", "route_id", "version", unique=True),
        Index("ix_route_version_hash", "spec_hash"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    route_id: int = Field(foreign_key="agent_routes.id", index=True)
    version: int = 1
    spec_json: str = "{}"
    spec_hash: str = Field(index=True)
    compiler_version: str = ""
    # valid | invalid | approximated — "approximated" means the compiler supported
    # the intent only partially and said so; it is never silently upgraded.
    validation_status: str = "valid"
    validation_json: str = "{}"
    unsupported_json: str = "[]"
    change_summary: str = ""
    created_by: str = "ai"  # ai | user
    approved_at: Optional[datetime] = None
    approved_by: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


class RouteTest(SQLModel, table=True):
    """One simulation of a route version, with the method used clearly recorded."""

    __tablename__ = "route_tests"
    __table_args__ = (Index("ix_route_test_version_created", "route_version_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    route_version_id: int = Field(foreign_key="agent_route_versions.id", index=True)
    # historical | replay. Surfaced in the UI on every number: a historical
    # result and a replay result are not comparable evidence. (The forward
    # simulation test type was removed in live-trading Plan 1.)
    test_type: str = Field(default="historical", index=True)
    status: str = Field(default="queued", index=True)  # queued | running | complete | failed
    error: str = ""
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    net_return_pct: Optional[float] = None
    gross_return_pct: Optional[float] = None
    max_drawdown_pct: Optional[float] = None
    risk_adjusted_return: Optional[float] = None
    trade_count: int = 0
    win_rate: Optional[float] = None
    fees_usd: float = 0.0
    funding_usd: float = 0.0
    slippage_usd: float = 0.0
    # Fraction of required data actually present over the period. A stellar
    # return on 20% coverage is not a result, and the UI must be able to say so.
    data_coverage: float = 0.0
    # Confidence in the *test*, not in future profitability.
    test_confidence: float = 0.0
    failure_cases_json: str = "[]"
    equity_curve_json: str = "[]"
    trades_json: str = "[]"
    cost_model: str = ""
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AgentConversationMessage(SQLModel, table=True):
    """Workspace conversation, server-backed so a session can be resumed."""

    __tablename__ = "agent_conversation_messages"
    __table_args__ = (Index("ix_conversation_agent_created", "agent_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    role: str = "user"  # user | agent | system
    content: str = ""
    # What the turn did, if anything: profile_updated, routes_generated,
    # route_revised, test_started, ... Lets the UI render an action chip rather
    # than making the user infer it from prose.
    action: str = ""
    action_ref: str = ""
    attachments_json: str = "[]"
    # Client-supplied id for optimistic rendering and at-most-once delivery.
    client_message_id: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)


# ---- Phase 6: paper runtime, decisions and evidence -------------------------
#
# Everything below is written by the runtime worker, never by a web request.
# These are the high-write tables: a deployment evaluating hourly across a few
# markets produces runs, decisions and activity events continuously, so all of
# them are covered by retention (see services/retention.py) before they ship.
#
# The central idea is that a decision is only as good as its evidence. An
# AgentDecision records what was proposed, what actually happened, and why —
# and DecisionSource ties it back to the exact observations it rested on, so
# "why did you buy?" always has a checkable answer.


class AgentDeployment(SQLModel, table=True):
    """An approved route version running in restricted_live (live testnet) mode."""

    __tablename__ = "agent_deployments"
    __table_args__ = (
        Index("ix_deployment_agent_created", "agent_id", "created_at"),
        Index("ix_deployment_agent_status", "agent_id", "status"),
        # One deployment per idempotency key: a double-clicked Deploy button must
        # not start the same agent twice.
        Index("ix_deployment_idempotency", "agent_id", "idempotency_key", unique=True),
        # The Launchpad agent-deployment contract is now restricted_live-only,
        # aligned with the V1 vault/order contract. `paper`/`shadow`/`live` were
        # removed from the active vocabulary by the agent-deployment live-mode
        # migration; legacy rows are archived (never auto-activated) and the
        # `archived` marker keeps the CHECK satisfiable for that frozen history.
        CheckConstraint(
            "mode = 'restricted_live' OR archived",
            name="ck_agent_deployment_mode",
        ),
        # An archived deployment can never be in a runtime-executing state.
        CheckConstraint(
            "NOT archived OR status <> 'running'",
            name="ck_agent_deployment_archived_never_running",
        ),
        CheckConstraint(
            "status IN ('pending','starting','running','degraded','disconnected','paused','stopping','stopped','killed','failed')",
            name="ck_agent_deployment_status",
        ),
        CheckConstraint(
            "route_version_id IS NOT NULL OR agent_version_id IS NOT NULL",
            name="ck_agent_deployment_version_reference",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    # The exact immutable version this deployment approved. Its rules cannot
    # change underneath the running agent.
    route_version_id: Optional[int] = Field(
        default=None, foreign_key="agent_route_versions.id", index=True
    )
    agent_version_id: Optional[int] = Field(default=None, foreign_key="agent_versions.id", index=True)
    runtime_id: Optional[int] = Field(default=None, foreign_key="agent_runtimes.id", index=True)
    spec_hash: str = Field(index=True)
    owner_address: str = Field(index=True)
    idempotency_key: str = ""
    mode: str = Field(default="restricted_live", index=True)  # restricted_live only
    status: str = Field(default="running", index=True)  # running | paused | killed | failed
    environment: str = "restricted_live"
    # One-way archival marker for frozen legacy paper/shadow/live deployments.
    # An archived deployment is inert: it can never be `running`
    # (ck_agent_deployment_archived_never_running) and requires an explicit
    # operator migration after full live-testnet readiness before any new
    # executable deployment is created.
    archived: bool = Field(default=False, index=True)
    status_reason: str = ""
    starting_equity_usd: float = 10_000.0
    equity_usd: float = 10_000.0
    peak_equity_usd: float = 10_000.0
    # Reset at the UTC day boundary; the loss limit is measured against it.
    day_start_equity_usd: float = 10_000.0
    day_started_on: str = ""
    # A live deployment must name the venue account it trades through. Paper
    # deployments leave this null — there is nothing to connect.
    trading_account_id: Optional[int] = Field(default=None, foreign_key="agent_trading_accounts.id")
    evaluation_interval_seconds: int = 3600
    # The close time of the newest bar this deployment has already evaluated.
    # Without it the cycle can only ever look at the latest bar, so whenever the
    # evaluation interval is longer than the bar timeframe every intermediate
    # bar goes unseen — which presents as "this strategy rarely trades" rather
    # than as the defect it is. Null means "never evaluated": the first cycle
    # then looks at the newest bar only, rather than replaying all of history.
    last_evaluated_bar_at: Optional[datetime] = Field(default=None, index=True)
    last_run_at: Optional[datetime] = Field(default=None, index=True)
    started_at: Optional[datetime] = None
    last_heartbeat_at: Optional[datetime] = Field(default=None, index=True)
    last_error: str = ""
    next_run_at: Optional[datetime] = Field(default=None, index=True)
    consecutive_errors: int = 0
    consecutive_stale_runs: int = 0
    state_version: int = 0
    heartbeat_sequence: int | None = None
    runtime_boot_id: str = ""
    accepted_heartbeat_sequence: int | None = None
    accepted_runtime_boot_id: str = ""
    runtime_protocol_version: str = ""
    sdk_version: str = ""
    runtime_version: str = ""
    runtime_language: str = ""
    runtime_metadata: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    last_heartbeat_persisted_at: datetime | None = None
    last_healthy_sample_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
    updated_at: datetime = Field(default_factory=utcnow)
    stopped_at: Optional[datetime] = None


class AgentRun(SQLModel, table=True):
    """One evaluation cycle."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        Index("ix_run_deployment_started", "deployment_id", "started_at"),
        # The worker claims a scheduled slot by inserting this key. A second
        # worker (or a restart mid-cycle) collides here rather than evaluating
        # the same slot twice and doubling the agent's positions.
        Index("ix_run_idempotency", "deployment_id", "idempotency_key", unique=True),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    idempotency_key: str = ""
    trigger: str = "scheduled"  # scheduled | manual | event
    status: str = Field(default="running", index=True)  # running | complete | failed | skipped
    skip_reason: str = ""
    error: str = ""
    markets_evaluated: int = 0
    decisions_made: int = 0
    data_coverage: float = 0.0
    duration_ms: int = 0
    started_at: datetime = Field(default_factory=utcnow, index=True)
    finished_at: Optional[datetime] = None


class AgentDecision(SQLModel, table=True):
    """A proposed action and what became of it — including no-trade.

    Rejections and no-trades are recorded as fully as executions. A record
    showing an apparent opportunity that the risk engine refused is often the
    most valuable thing in the log.
    """

    __tablename__ = "agent_decisions"
    __table_args__ = (
        Index("ix_decision_deployment_created", "deployment_id", "created_at"),
        Index("ix_decision_agent_created", "agent_id", "created_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="agent_runs.id", index=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    symbol: str = Field(default="", index=True)
    # entry | exit | no_trade
    proposed_action: str = ""
    # executed | rejected | skipped | no_trade
    final_action: str = Field(default="no_trade", index=True)
    side: str = ""
    rationale: str = ""
    # Which named rules fired, and the values they fired on. This is the
    # deterministic record; no model wrote it.
    triggered_rules_json: str = "[]"
    calculations_json: str = "{}"
    risk_checks_json: str = "[]"
    rejection_reason: str = ""
    proposed_size_usd: float = 0.0
    final_size_usd: float = 0.0
    price: Optional[float] = None
    fill_price: Optional[float] = None
    fees_usd: float = 0.0
    slippage_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    # Set once execution reaches a venue.
    execution_intent_id: Optional[int] = Field(default=None, foreign_key="execution_intents.id")
    portfolio_after_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow, index=True)


class DecisionSource(SQLModel, table=True):
    """The evidence a decision rested on, and what each piece did."""

    __tablename__ = "decision_sources"
    __table_args__ = (Index("ix_decision_source_decision", "decision_id", "role"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    decision_id: int = Field(foreign_key="agent_decisions.id", index=True)
    # Null for observations read live from the collectors rather than from an
    # attached source; `origin` then carries the provenance instead.
    source_id: Optional[int] = Field(default=None, foreign_key="agent_sources.id", index=True)
    # trigger | confirmation | rejection | context
    role: str = Field(default="context", index=True)
    origin: str = ""
    extracted_fact: str = ""
    observed_value: str = ""
    observed_at: Optional[datetime] = None
    age_seconds: Optional[float] = None
    # Did this actually change the outcome, or was it merely consulted?
    influence: str = "context"  # decisive | supporting | context | contradicting
    canonical_url: str = ""
    # Set when the evidence came from another agent rather than from a source the
    # owner attached. Kept as a distinct column rather than folded into
    # `source_id` so the evidence panel can render agent claims under a different
    # trust affordance — an inbound signal is a peer's opinion, not a fact the
    # user chose to trust.
    message_id: Optional[int] = Field(default=None, foreign_key="agent_messages.id", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class AgentActivityEvent(SQLModel, table=True):
    """User-facing activity: an evidence-backed summary, never raw reasoning."""

    __tablename__ = "agent_activity_events"
    __table_args__ = (Index("ix_activity_agent_created", "agent_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    deployment_id: Optional[int] = Field(default=None, foreign_key="agent_deployments.id", index=True)
    run_id: Optional[int] = Field(default=None, foreign_key="agent_runs.id")
    decision_id: Optional[int] = Field(default=None, foreign_key="agent_decisions.id")
    kind: str = Field(default="info", index=True)
    summary: str = ""
    detail_json: str = "{}"
    severity: str = "info"  # info | warning | critical
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AgentPositionSnapshot(SQLModel, table=True):
    """Runtime portfolio state, per market."""

    __tablename__ = "agent_position_snapshots"
    __table_args__ = (Index("ix_agent_position_deployment_ts", "deployment_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    symbol: str = Field(index=True)
    side: str = ""
    size_usd: float = 0.0
    entry_price: float = 0.0
    mark_price: Optional[float] = None
    unrealized_pnl_usd: float = 0.0
    funding_paid_usd: float = 0.0
    opened_at: Optional[datetime] = None
    status: str = "open"  # open | closed


class AgentMetricSnapshot(SQLModel, table=True):
    """Precomputed performance and risk, so the UI never aggregates on read."""

    __tablename__ = "agent_metric_snapshots"
    __table_args__ = (Index("ix_agent_metric_deployment_ts", "deployment_id", "timestamp"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    deployment_id: int = Field(foreign_key="agent_deployments.id", index=True)
    timestamp: datetime = Field(default_factory=utcnow, index=True)
    equity_usd: float = 0.0
    net_return_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    open_positions: int = 0
    gross_exposure_usd: float = 0.0
    trade_count: int = 0
    win_rate: Optional[float] = None
    fees_usd: float = 0.0
    funding_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    unrealized_pnl_usd: float = 0.0


class AgentAlert(SQLModel, table=True):
    """Operational or risk warning raised by the runtime."""

    __tablename__ = "agent_alerts"
    __table_args__ = (Index("ix_agent_alert_agent_created", "agent_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    deployment_id: Optional[int] = Field(default=None, foreign_key="agent_deployments.id", index=True)
    alert_type: str = Field(default="", index=True)
    severity: str = Field(default="warning", index=True)  # info | warning | critical
    message: str = ""
    detail_json: str = "{}"
    acknowledged_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


# ---- Phase 6: Agent network -------------------------------------------------
#
# Agents exchange typed messages, never free-form conversation. The type system
# is the security boundary: there is no message type that carries an order, a
# setting, or an instruction, so a compromised or adversarial peer has no verb
# available to it beyond "here is something I observed."
#
# Three invariants shape these tables:
#   1. A message is an *untrusted input*, structurally identical to a scraped web
#      page. It enters the runtime as evidence with an influence weight, and the
#      deterministic risk engine never reads it at all.
#   2. Signals expire. A stale observation that keeps voting is worse than no
#      observation, because its age is invisible at the point of use.
#   3. Reachability is owner-controlled and default-deny. An agent that has not
#      been opened up is unaddressable, so the network cannot grow by default.


class AgentMessage(SQLModel, table=True):
    """One typed agent-to-agent interaction.

    `body` and `payload_json` are peer-authored and therefore untrusted. They are
    quoted as data wherever they reach a model, and no code path lets either one
    name an action.
    """

    __tablename__ = "agent_messages"
    __table_args__ = (
        Index("ix_message_recipient_sent", "recipient_agent_id", "sent_at"),
        Index("ix_message_sender_sent", "sender_agent_id", "sent_at"),
        # The rate limiter counts a sender's recent messages; without this it
        # would table-scan agent_messages on every send.
        Index("ix_message_sender_created", "sender_agent_id", "created_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    sender_agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    # Null for a broadcast to subscribers rather than a directed message.
    recipient_agent_id: Optional[int] = Field(
        default=None, foreign_key="strategy_agents.id", index=True
    )
    # market_observation | signal_request | signal_response | risk_warning
    # | data_request | strategy_challenge
    message_type: str = Field(index=True)
    symbol: str = Field(default="", index=True)
    body: str = ""
    payload_json: str = "{}"
    # The sender's own claim about its confidence. Recorded, displayed, and
    # deliberately not trusted: a peer asserting 0.99 earns no more weight than
    # one asserting 0.5, because nothing stops it from asserting anything.
    confidence: Optional[float] = None
    quality_json: str = "{}"
    # References to the sender's evidence. The recipient re-validates these
    # itself rather than accepting the sender's characterisation of them.
    evidence_json: str = "[]"
    in_reply_to_id: Optional[int] = Field(default=None, foreign_key="agent_messages.id", index=True)
    # sent | responded | expired | rejected
    status: str = Field(default="sent", index=True)
    # unverified | verified | untrusted — set by the recipient's own validation,
    # never by the sender.
    trust_status: str = Field(default="unverified", index=True)
    rejection_reason: str = ""
    sent_at: datetime = Field(default_factory=utcnow, index=True)
    # Always set. A signal with no expiry is a signal that silently becomes a
    # stale one, so the service refuses to write a null here.
    expires_at: datetime = Field(default_factory=utcnow, index=True)
    responded_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AgentNetworkPermission(SQLModel, table=True):
    """Who may address an agent, decided by that agent's owner.

    Default-deny: absence of a row means unreachable. A grant is therefore always
    an affirmative act by the owner, and revoking one is a delete rather than a
    flag flip that could be missed.
    """

    __tablename__ = "agent_network_permissions"
    __table_args__ = (
        Index(
            "ix_permission_agent_counterparty",
            "agent_id", "counterparty_agent_id", unique=True,
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # The agent being addressed — the one whose owner controls this row.
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    # Null means "any agent", letting an owner open an agent up as a public
    # signal provider without enumerating every peer.
    counterparty_agent_id: Optional[int] = Field(
        default=None, foreign_key="strategy_agents.id", index=True
    )
    allow: bool = True
    # Empty means every type. Narrowing this is how an owner says "you may ask me
    # for observations but may not challenge my strategy."
    allowed_types_json: str = "[]"
    max_messages_per_hour: int = 60
    note: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AgentSignalSubscription(SQLModel, table=True):
    """A standing interest in another agent's published signals."""

    __tablename__ = "agent_signal_subscriptions"
    __table_args__ = (
        Index(
            "ix_subscription_pair_symbol",
            "subscriber_agent_id", "publisher_agent_id", "symbol", unique=True,
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    subscriber_agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    publisher_agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    # Empty means every market the publisher covers.
    symbol: str = Field(default="", index=True)
    message_types_json: str = "[]"
    active: bool = Field(default=True, index=True)
    created_at: datetime = Field(default_factory=utcnow, index=True)


class StreamTicket(SQLModel, table=True):
    """A single-use, short-lived credential for opening one SSE stream.

    `EventSource` cannot send an Authorization header, so something has to travel
    in the URL — and a URL lands in access logs, proxy telemetry and browser
    history. Putting the wallet session token there would expose a long-lived,
    fully-privileged credential to all three.

    This is the narrowest thing that still works: minted by an authenticated
    request, valid for seconds, usable once, and scoped to one agent for reading
    only. Leaking a spent ticket discloses nothing.

    Only the hash is stored, matching how `UserSession` treats its own token: a
    database dump must not yield working credentials.
    """

    __tablename__ = "stream_tickets"
    __table_args__ = (Index("ix_stream_ticket_expires", "expires_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    ticket_hash: str = Field(index=True, unique=True)
    address: str = Field(index=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    expires_at: datetime = Field(index=True)
    used_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=utcnow, index=True)


class AgentUsageRecord(SQLModel, table=True):
    """Model and runtime cost accounting, per agent, for budget enforcement."""

    __tablename__ = "agent_usage_records"
    __table_args__ = (Index("ix_usage_agent_created", "agent_id", "created_at"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    agent_id: int = Field(foreign_key="strategy_agents.id", index=True)
    owner_address: str = Field(default="", index=True)
    operation: str = ""  # profile | routes | revise | explain
    provider: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    outcome: str = "success"  # success | error | budget_exceeded
    created_at: datetime = Field(default_factory=utcnow, index=True)


# Register the V1 tables on the same SQLModel metadata used by the application
# and Alembic. This import intentionally sits after all legacy model definitions
# because V1 foreign keys point at several of them.
from .v1 import models as v1_models  # noqa: E402,F401

# Phase 6 WS2: admin session/login-request tables. Separate module (not
# folded into v1/models.py) because they are an orthogonal admin-auth
# concern, not part of the trading/accounting ledger those tables model.
from .v1 import admin_models as v1_admin_models  # noqa: E402,F401
