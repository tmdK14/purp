"""Pydantic response schemas for the API layer."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel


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


class CollectResult(BaseModel):
    ok: bool
    venues: list[str]
    markets_seen: int
    snapshots_written: int
    scored: int
    errors: list[str]
    duration_seconds: float
