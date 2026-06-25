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
    # Movers character badges (Clean Breakout / High-Vol Chop / Confirmed by OI…).
    mover_labels: list[str] = []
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


class CollectResult(BaseModel):
    ok: bool
    venues: list[str]
    markets_seen: int
    snapshots_written: int
    scored: int
    errors: list[str]
    duration_seconds: float
