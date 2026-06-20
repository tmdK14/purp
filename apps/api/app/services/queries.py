"""Read-side helpers that assemble the latest state per market for the API."""
from __future__ import annotations

from typing import Optional

from sqlmodel import Session, select

from ..models import (
    Market,
    MarketSnapshot,
    MetricScore,
    OrderbookSnapshot,
    Venue,
)
from . import metrics as M


def _latest(session: Session, model, market_id: int):
    return session.exec(
        select(model).where(model.market_id == market_id).order_by(model.timestamp.desc())
    ).first()


def _prev_oi(session: Session, market_id: int, current_ts) -> Optional[float]:
    row = session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market_id, MarketSnapshot.timestamp < current_ts)
        .order_by(MarketSnapshot.timestamp.desc())
    ).first()
    return row.open_interest_usd if row else None


def market_public_id(venue_slug: str, symbol: str) -> str:
    return f"{venue_slug}:{symbol}"


def build_rows(session: Session) -> list[dict]:
    """Assemble one row per active market with latest snapshot/orderbook/score."""
    markets = session.exec(select(Market).where(Market.is_active == True)).all()  # noqa: E712
    venues = {v.id: v for v in session.exec(select(Venue)).all()}
    rows: list[dict] = []
    for m in markets:
        venue = venues.get(m.venue_id)
        if venue is None:
            continue
        ms = _latest(session, MarketSnapshot, m.id)
        ob = _latest(session, OrderbookSnapshot, m.id)
        sc = _latest(session, MetricScore, m.id)
        if ms is None:
            continue
        prev_oi = _prev_oi(session, m.id, ms.timestamp)
        rows.append(
            {
                "db_id": m.id,
                "market_id": market_public_id(venue.slug, m.symbol),
                "symbol": m.symbol,
                "venue": venue.name,
                "venue_slug": venue.slug,
                "venue_type": venue.type,
                "base_asset": m.base_asset,
                "quote_asset": m.quote_asset,
                "contract_type": m.contract_type,
                "quality_score": round(sc.quality_score, 1) if sc and sc.quality_score is not None else None,
                "interest_score": round(sc.interest_score, 1) if sc and sc.interest_score is not None else None,
                "price": ms.mark_price or ms.last_price,
                "price_change_24h": ms.price_change_24h,
                "volume_24h": ms.volume_24h,
                "open_interest": ms.open_interest,
                "open_interest_usd": ms.open_interest_usd,
                "oi_change_pct": M.pct_change(ms.open_interest_usd, prev_oi),
                "funding_rate": ms.funding_rate,
                "annualized_funding": M.annualized_funding(ms.funding_rate, ms.funding_interval_hours),
                "spread_bps": round(ob.spread_bps, 3) if ob and ob.spread_bps is not None else None,
                "basis_bps": round(ms.basis_bps, 2) if ms.basis_bps is not None else None,
                "status_tags": sc.status_tags.split(",") if sc and sc.status_tags else [],
                "reason": sc.explanation if sc else "No score yet. Run the collector.",
                "_ms": ms,
                "_ob": ob,
                "_sc": sc,
            }
        )
    return rows
