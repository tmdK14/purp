from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

from ..database import get_session
from ..models import Market, MarketSnapshot, MetricScore, OrderbookSnapshot, Venue
from ..schemas import (
    BestVenueEntry,
    ExecutionPreviewResponse,
    MarketDetail,
    MarketTopRow,
    OpportunityCard,
    OrderPreviewRequest,
    OrderPreviewResponse,
    RegimeSummary,
    TradeLinkResponse,
    VenueComparisonResponse,
)
from ..services.queries import get_rows, market_public_id
from ..services.opportunities import build_opportunities, build_regime
from ..services.order_intent import build_order_preview
from ..services.trade_links import resolve_trade_link
from ..services.venue_comparison import (
    best_venues_map,
    build_execution_preview,
    build_venue_comparison,
)

router = APIRouter(tags=["markets"])


def _row_for_market(rows: list[dict], market_id: str) -> Optional[dict]:
    return next((r for r in rows if r["market_id"] == market_id), None)

_SORT_KEYS = {
    "quality": "quality_score",
    "interest": "interest_score",
    "volume": "volume_24h",
    "oi_change": "oi_change_pct",
    "funding": "annualized_funding",
}


def _resolve_market(session: Session, market_id: str) -> tuple[Market, Venue]:
    """Accept either the numeric db id or the 'venue:symbol' public id."""
    market: Optional[Market] = None
    if ":" in market_id:
        slug, symbol = market_id.split(":", 1)
        venue = session.exec(select(Venue).where(Venue.slug == slug)).first()
        if venue:
            market = session.exec(
                select(Market).where(Market.venue_id == venue.id, Market.symbol == symbol)
            ).first()
    elif market_id.isdigit():
        market = session.get(Market, int(market_id))

    if market is None:
        raise HTTPException(status_code=404, detail="market not found")
    venue = session.get(Venue, market.venue_id)
    return market, venue


def _filtered_sorted(
    rows: list[dict],
    *,
    venue: Optional[str],
    asset: Optional[str],
    min_quality: Optional[float],
    min_interest: Optional[float],
    market_type: Optional[str],
    hide_dead: bool,
    sort_by: str,
    asset_class: Optional[str] = None,
) -> list[dict]:
    def keep(r: dict) -> bool:
        if venue and r["venue_slug"] != venue:
            return False
        if asset_class and r.get("asset_class", "crypto") != asset_class:
            return False
        if asset:
            a = asset.upper()
            # Exact base/symbol match — a substring test made "ETH" also match
            # WETH, ETHFI, STETH, etc. Use the feed's client-side search for fuzzy.
            if a != r["base_asset"].upper() and a != r["symbol"].upper():
                return False
        if min_quality is not None and (r["quality_score"] or 0) < min_quality:
            return False
        if min_interest is not None and (r["interest_score"] or 0) < min_interest:
            return False
        if market_type and r["venue_type"].upper() != market_type.upper():
            return False
        if hide_dead and "Dead Market" in r["status_tags"]:
            return False
        return True

    filtered = [r for r in rows if keep(r)]
    key = _SORT_KEYS.get(sort_by, "quality_score")
    filtered.sort(key=lambda r: (r.get(key) is None, -(r.get(key) or 0)))
    return filtered


def _to_top_row(r: dict, rank: int) -> MarketTopRow:
    return MarketTopRow(
        rank=rank,
        market_id=r["market_id"],
        db_id=r["db_id"],
        symbol=r["symbol"],
        venue=r["venue"],
        venue_slug=r["venue_slug"],
        venue_type=r["venue_type"],
        base_asset=r["base_asset"],
        quote_asset=r["quote_asset"],
        asset_class=r.get("asset_class", "crypto"),
        quality_score=r["quality_score"],
        interest_score=r["interest_score"],
        price=r["price"],
        price_change_24h=r["price_change_24h"],
        volume_24h=r["volume_24h"],
        open_interest=r["open_interest"],
        open_interest_usd=r["open_interest_usd"],
        oi_change_pct=r["oi_change_pct"],
        funding_rate=r["funding_rate"],
        annualized_funding=r["annualized_funding"],
        spread_bps=r["spread_bps"],
        basis_bps=r["basis_bps"],
        age_seconds=r.get("age_seconds"),
        stale=r.get("stale", False),
        status_tags=[t for t in r["status_tags"] if t],
        reason=r["reason"],
    )


# Hard ceiling on a single /markets response. The screener is "every market", so
# the default returns everything up to this bound; beyond it, callers must page
# with limit/offset. Bounds payload size (and abuse) as the universe grows.
_MARKETS_MAX_PAGE = 2000


def _paginate(rows: list, limit: Optional[int], offset: int) -> list:
    page_size = min(limit, _MARKETS_MAX_PAGE) if limit is not None else _MARKETS_MAX_PAGE
    return rows[offset : offset + page_size]


@router.get("/markets", response_model=list[MarketTopRow])
def list_markets(
    venue: Optional[str] = None,
    asset: Optional[str] = None,
    asset_class: Optional[str] = Query(None, description="crypto or pre_ipo"),
    min_quality: Optional[float] = None,
    min_interest: Optional[float] = None,
    market_type: Optional[str] = Query(None, description="CEX or DEX"),
    hide_dead: bool = False,
    sort_by: str = "quality",
    limit: Optional[int] = Query(None, ge=1, description=f"page size (max {_MARKETS_MAX_PAGE})"),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
):
    rows = get_rows(session)
    rows = _filtered_sorted(
        rows,
        venue=venue,
        asset=asset,
        min_quality=min_quality,
        min_interest=min_interest,
        market_type=market_type,
        hide_dead=hide_dead,
        sort_by=sort_by,
        asset_class=asset_class,
    )
    page = _paginate(rows, limit, offset)
    # Rank reflects global position so paging stays consistent.
    return [_to_top_row(r, offset + i + 1) for i, r in enumerate(page)]


@router.get("/markets/top", response_model=list[MarketTopRow])
def top_markets(
    limit: int = 25,
    sort_by: str = "interest",
    venue: Optional[str] = None,
    session: Session = Depends(get_session),
):
    rows = get_rows(session)
    rows = _filtered_sorted(
        rows,
        venue=venue,
        asset=None,
        min_quality=None,
        min_interest=None,
        market_type=None,
        hide_dead=True,
        sort_by=sort_by,
    )
    return [_to_top_row(r, i + 1) for i, r in enumerate(rows[:limit])]


@router.get("/markets/opportunities", response_model=list[OpportunityCard])
def opportunities(
    bucket: str = Query("hot", description="hot|clean|crowded_long|crowded_short|oi_expansion|high_risk"),
    limit: int = 30,
    asset_class: Optional[str] = Query(
        None, description="crypto (default feed) or pre_ipo (dedicated category)"
    ),
    session: Session = Depends(get_session),
):
    """Ranked, explained opportunities for the Hot-Right-Now homepage feed."""
    rows = get_rows(session)
    return build_opportunities(rows, bucket=bucket, limit=limit, asset_class=asset_class)


@router.get("/markets/regime", response_model=RegimeSummary)
def regime(session: Session = Depends(get_session)):
    """Market-regime summary stats for the intelligence header."""
    return build_regime(get_rows(session))


@router.get("/markets/best-venues", response_model=list[BestVenueEntry])
def best_venues(
    asset_class: Optional[str] = Query(None, description="crypto or pre_ipo"),
    session: Session = Depends(get_session),
):
    """Best venue per base asset across the universe, for feed Trade-routing.

    Declared before `/markets/{market_id}` so the literal path wins the match.
    """
    rows = get_rows(session)
    return best_venues_map(rows, asset_class)


@router.get("/markets/{market_id}", response_model=MarketDetail)
def market_detail(market_id: str, session: Session = Depends(get_session)):
    market, venue = _resolve_market(session, market_id)
    ms = session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market.id)
        .order_by(MarketSnapshot.timestamp.desc())
    ).first()
    ob = session.exec(
        select(OrderbookSnapshot)
        .where(OrderbookSnapshot.market_id == market.id)
        .order_by(OrderbookSnapshot.timestamp.desc())
    ).first()
    sc = session.exec(
        select(MetricScore)
        .where(MetricScore.market_id == market.id)
        .order_by(MetricScore.timestamp.desc())
    ).first()
    return MarketDetail(
        db_id=market.id,
        market_id=market_public_id(venue.slug, market.symbol),
        symbol=market.symbol,
        venue=venue.name,
        venue_slug=venue.slug,
        base_asset=market.base_asset,
        quote_asset=market.quote_asset,
        contract_type=market.contract_type,
        quality_score=round(sc.quality_score, 1) if sc and sc.quality_score is not None else None,
        interest_score=round(sc.interest_score, 1) if sc and sc.interest_score is not None else None,
        explanation=sc.explanation if sc else "",
        status_tags=sc.status_tags.split(",") if sc and sc.status_tags else [],
        latest_snapshot=ms.model_dump() if ms else None,
        latest_orderbook=ob.model_dump() if ob else None,
        latest_scores=sc.model_dump() if sc else None,
    )


@router.get("/markets/{market_id}/venue-comparison", response_model=VenueComparisonResponse)
def venue_comparison(market_id: str, session: Session = Depends(get_session)):
    """Compare every venue carrying this market's asset and pick the best one."""
    market, venue = _resolve_market(session, market_id)
    public_id = market_public_id(venue.slug, market.symbol)
    rows = get_rows(session)
    return build_venue_comparison(rows, market.base_asset or market.symbol, public_id)


@router.get("/markets/{market_id}/execution-preview", response_model=ExecutionPreviewResponse)
def execution_preview(market_id: str, session: Session = Depends(get_session)):
    """Pre-trade intelligence panel for one market (NOT an order ticket)."""
    market, venue = _resolve_market(session, market_id)
    public_id = market_public_id(venue.slug, market.symbol)
    rows = get_rows(session)
    row = _row_for_market(rows, public_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no live data for this market yet")
    return build_execution_preview(row)


@router.post("/markets/{market_id}/order-preview", response_model=OrderPreviewResponse)
def order_preview(
    market_id: str, req: OrderPreviewRequest, session: Session = Depends(get_session)
):
    """Estimate a hypothetical order's cost (slippage/funding/liq) — no order placed.

    Pure calc over the cached row + order book; nothing is stored. Invalid inputs
    (bad side, no/both sizes, leverage < 1) return 400.
    """
    market, venue = _resolve_market(session, market_id)
    public_id = market_public_id(venue.slug, market.symbol)
    rows = get_rows(session)
    row = _row_for_market(rows, public_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no live data for this market yet")
    try:
        return build_order_preview(
            row,
            req.side,
            size_usd=req.size_usd,
            size_base=req.size_base,
            leverage=req.leverage,
            holding_hours=req.holding_hours,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/trade-links/{market_id}", response_model=TradeLinkResponse)
def trade_link(market_id: str, session: Session = Depends(get_session)):
    """Resolve the external venue link for a market (deep link or venue home)."""
    market, venue = _resolve_market(session, market_id)
    link = resolve_trade_link(venue.slug, market.symbol, market.base_asset)
    return TradeLinkResponse(
        market_id=market_public_id(venue.slug, market.symbol),
        venue=venue.name,
        venue_slug=venue.slug,
        symbol=market.symbol,
        trade_url=link["trade_url"],
        is_deep_link=link["is_deep_link"],
        venue_home=link["venue_home"],
    )


# Chart series must show the MOST RECENT `limit` points, then read left-to-right
# in time. `ORDER BY ... ASC LIMIT n` returns the OLDEST n rows, which freezes the
# charts on ancient history once a market has more than n snapshots (every recent
# timeframe then looks empty). So take the newest n descending, then reverse to
# ascending for plotting.
def market_series(session: Session, market_id: int, limit: int = 500) -> list[MarketSnapshot]:
    rows = session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market_id)
        .order_by(MarketSnapshot.timestamp.desc())
        .limit(limit)
    ).all()
    return list(reversed(rows))


def _series(session: Session, market_id: int, field: str, limit: int = 500) -> list[dict]:
    return [
        {"timestamp": r.timestamp, "value": getattr(r, field)}
        for r in market_series(session, market_id, limit)
    ]


@router.get("/markets/{market_id}/metrics")
def market_metrics(market_id: str, session: Session = Depends(get_session)):
    market, venue = _resolve_market(session, market_id)
    snaps = market_series(session, market.id)
    return {
        "market_id": market_public_id(venue.slug, market.symbol),
        "price": [{"timestamp": s.timestamp, "value": s.mark_price} for s in snaps],
        "volume": [{"timestamp": s.timestamp, "value": s.volume_24h} for s in snaps],
    }


@router.get("/markets/{market_id}/score")
def market_score(market_id: str, session: Session = Depends(get_session)):
    market, _ = _resolve_market(session, market_id)
    rows = session.exec(
        select(MetricScore)
        .where(MetricScore.market_id == market.id)
        .order_by(MetricScore.timestamp.desc())
        .limit(500)
    ).all()
    return [
        {
            "timestamp": r.timestamp,
            "quality_score": r.quality_score,
            "interest_score": r.interest_score,
        }
        for r in reversed(rows)
    ]


@router.get("/markets/{market_id}/funding")
def market_funding(market_id: str, session: Session = Depends(get_session)):
    market, _ = _resolve_market(session, market_id)
    return _series(session, market.id, "funding_rate")


@router.get("/markets/{market_id}/open-interest")
def market_open_interest(market_id: str, session: Session = Depends(get_session)):
    market, _ = _resolve_market(session, market_id)
    return _series(session, market.id, "open_interest_usd")


@router.get("/markets/{market_id}/orderbook")
def market_orderbook(market_id: str, session: Session = Depends(get_session)):
    market, _ = _resolve_market(session, market_id)
    rows = session.exec(
        select(OrderbookSnapshot)
        .where(OrderbookSnapshot.market_id == market.id)
        .order_by(OrderbookSnapshot.timestamp.desc())
        .limit(50)
    ).all()
    return [r.model_dump() for r in rows]
