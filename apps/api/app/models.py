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
