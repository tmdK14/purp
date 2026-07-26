"""Read-side helpers that assemble the latest state per market for the API.

Hot path: every read endpoint (markets, opportunities, regime, top) needs "the
latest snapshot/orderbook/score per market". Doing that per-market is an N+1
explosion (~4 queries × thousands of markets). Instead we:

  1. Load latest (+ previous OI) per market in a few set-based queries.
  2. Cache the assembled rows in memory and refresh them right after each
     collection, so reads serve from RAM in well under a millisecond.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Optional

from sqlalchemy import func, text
from sqlalchemy import select as sa_select
from sqlalchemy import update as sa_update
from sqlmodel import Session, select

from ..models import (
    Market,
    MarketSnapshot,
    MetricScore,
    OrderbookSnapshot,
    Venue,
)
from ..config import settings
from . import metrics as M


def market_public_id(venue_slug: str, symbol: str) -> str:
    return f"{venue_slug}:{symbol}"


def _age_seconds(ts) -> Optional[float]:
    """Seconds since a snapshot timestamp, tolerant of naive/aware datetimes."""
    if ts is None:
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts)
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)  # snapshots are written in UTC
    return max(0.0, (datetime.now(timezone.utc) - ts).total_seconds())


# ---------------------------------------------------------------------------
# Set-based "latest per market" loaders
# ---------------------------------------------------------------------------
def _latest_entities(session: Session, model) -> dict[int, object]:
    """Latest row per market_id for an ORM model, in one query."""
    mt = (
        select(model.market_id, func.max(model.timestamp).label("mt"))
        .group_by(model.market_id)
        .subquery()
    )
    stmt = select(model).join(
        mt, (model.market_id == mt.c.market_id) & (model.timestamp == mt.c.mt)
    )
    out: dict[int, object] = {}
    for obj in session.exec(stmt).all():
        out[obj.market_id] = obj  # ties collapse harmlessly
    return out


def _snapshots_latest(session: Session):
    """Latest snapshot row per market, in one window query."""
    MS = MarketSnapshot
    rn = func.row_number().over(
        partition_by=MS.market_id, order_by=MS.timestamp.desc()
    ).label("rn")
    sub = select(
        MS.market_id.label("market_id"),
        MS.timestamp.label("timestamp"),
        MS.mark_price.label("mark_price"),
        MS.last_price.label("last_price"),
        MS.index_price.label("index_price"),
        MS.basis_bps.label("basis_bps"),
        MS.funding_rate.label("funding_rate"),
        MS.funding_interval_hours.label("funding_interval_hours"),
        MS.open_interest.label("open_interest"),
        MS.open_interest_usd.label("open_interest_usd"),
        MS.volume_24h.label("volume_24h"),
        MS.price_change_24h.label("price_change_24h"),
        rn,
    ).subquery()

    latest: dict[int, object] = {}
    for row in session.execute(sa_select(sub).where(sub.c.rn == 1)).all():
        latest[row.market_id] = row
    return latest


def windowed_prev_values(
    session: Session,
    window_seconds: int,
    market_ids: Optional[list[int]] = None,
) -> dict[int, tuple]:
    """Per market, the (open_interest, volume_24h, mark_price) baseline for change
    signals.

    The baseline is the most recent snapshot that is at least `window_seconds`
    old, so OI/volume/price "change" reflects a fixed horizon (e.g. 1h) regardless
    of how fast we collect. Markets without a snapshot that old are absent from the
    result — callers must treat that as "no change yet" rather than fabricating a
    short-window delta. OI is returned in CONTRACT units (not USD) so the change
    is a positioning signal that doesn't move just because price moved; mark_price
    powers the short-horizon price-move (Movers) signal.
    """
    if window_seconds <= 0:
        return {}
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
    MS = MarketSnapshot
    rn = func.row_number().over(
        partition_by=MS.market_id, order_by=MS.timestamp.desc()
    ).label("rn")
    q = select(
        MS.market_id.label("market_id"),
        MS.open_interest.label("open_interest"),
        MS.volume_24h.label("volume_24h"),
        MS.mark_price.label("mark_price"),
        rn,
    ).where(MS.timestamp <= cutoff)
    if market_ids is not None:
        if not market_ids:
            return {}
        q = q.where(MS.market_id.in_(market_ids))
    sub = q.subquery()
    out: dict[int, tuple] = {}
    for row in session.execute(sa_select(sub).where(sub.c.rn == 1)).all():
        out[row.market_id] = (row.open_interest, row.volume_24h, row.mark_price)
    return out


def build_rows(session: Session) -> list[dict]:
    """Assemble one row per active market with latest snapshot/orderbook/score.

    Uses a handful of set-based queries instead of per-market lookups.
    """
    markets = session.exec(select(Market).where(Market.is_active == True)).all()  # noqa: E712
    venues = {v.id: v for v in session.exec(select(Venue)).all()}

    ms_latest = _snapshots_latest(session)
    # Change signals are measured over a fixed window (default 1h), not the gap to
    # the previous row, so a fast collection cadence improves freshness without
    # inflating "OI change".
    ms_prev = windowed_prev_values(session, settings.change_window_seconds)
    ob_latest = _latest_entities(session, OrderbookSnapshot)
    sc_latest = _latest_entities(session, MetricScore)

    rows: list[dict] = []
    for m in markets:
        venue = venues.get(m.venue_id)
        ms = ms_latest.get(m.id)
        if venue is None or ms is None:
            continue
        ob = ob_latest.get(m.id)
        sc = sc_latest.get(m.id)
        prev_oi, _prev_vol, prev_price = ms_prev.get(m.id) or (None, None, None)
        cur_price = ms.mark_price or ms.last_price
        age = _age_seconds(getattr(ms, "timestamp", None))
        # Stale once data is older than ~2.5 collection cycles (or 2 min floor):
        # a venue we skip on failure (see collect trust guard) ages its rows here.
        stale_after = max(120.0, settings.collect_interval_seconds * 2.5)
        rows.append(
            {
                "db_id": m.id,
                "age_seconds": round(age, 1) if age is not None else None,
                "stale": (age is not None and age > stale_after),
                "market_id": market_public_id(venue.slug, m.symbol),
                "symbol": m.symbol,
                "venue": venue.name,
                "venue_slug": venue.slug,
                "venue_type": venue.type,
                "base_asset": m.base_asset,
                "quote_asset": m.quote_asset,
                "contract_type": m.contract_type,
                "asset_class": m.asset_class,
                "quality_score": round(sc.quality_score, 1) if sc and sc.quality_score is not None else None,
                "interest_score": round(sc.interest_score, 1) if sc and sc.interest_score is not None else None,
                "risk_score": round(sc.risk_score, 1) if sc and sc.risk_score is not None else None,
                # Volatility percentile (0-100, high = habitually choppy). Already
                # persisted by scoring; surfaced here to volatility-normalize the
                # Movers ranking without a per-market raw-sigma column/migration.
                "volatility_score": round(sc.volatility_score, 1) if sc and sc.volatility_score is not None else None,
                # Liquidity composite + near-touch depth power the V2 execution
                # score (venue comparison / routing); harmless to the V1 feeds.
                "liquidity_score": round(sc.liquidity_score, 1) if sc and sc.liquidity_score is not None else None,
                "depth_10bps_bid": ob.depth_10bps_bid if ob else None,
                "depth_10bps_ask": ob.depth_10bps_ask if ob else None,
                "depth_50bps_bid": ob.depth_50bps_bid if ob else None,
                "depth_50bps_ask": ob.depth_50bps_ask if ob else None,
                "timestamp": ms.timestamp,
                "orderbook_timestamp": ob.timestamp if ob else None,
                "orderbook_age_seconds": (
                    round(_age_seconds(ob.timestamp), 1) if ob else None
                ),
                "best_bid": ob.best_bid if ob else None,
                "best_ask": ob.best_ask if ob else None,
                "price": cur_price,
                "price_change_24h": ms.price_change_24h,
                # Short-horizon price move over the change window (default 1h),
                # computed from our own snapshots so it's consistent across venues
                # whose 24h field resets at different times. Powers the Movers feed.
                "price_change_window": M.pct_change(cur_price, prev_price),
                "volume_24h": ms.volume_24h,
                "open_interest": ms.open_interest,
                "open_interest_usd": ms.open_interest_usd,
                # Contract-unit change (price-independent positioning signal).
                "oi_change_pct": M.pct_change(ms.open_interest, prev_oi),
                "funding_rate": ms.funding_rate,
                "annualized_funding": M.annualized_funding(ms.funding_rate, ms.funding_interval_hours),
                "spread_bps": round(ob.spread_bps, 3) if ob and ob.spread_bps is not None else None,
                "basis_bps": round(ms.basis_bps, 2) if ms.basis_bps is not None else None,
                "status_tags": sc.status_tags.split(",") if sc and sc.status_tags else [],
                "reason": sc.explanation if sc else "No score yet. Run the collector.",
            }
        )
    return rows


# ---------------------------------------------------------------------------
# In-memory cache (single process; refreshed after each collection)
# ---------------------------------------------------------------------------
_cache: dict = {"rows": None, "built_at": 0.0, "generation": 0}
_cache_lock = RLock()
_CACHE_TTL = 120.0  # safety fallback; collection refreshes the cache explicitly


@dataclass(frozen=True)
class RowsCacheSnapshot:
    """One atomic cache generation and its residence age."""

    rows: list[dict]
    age_seconds: float
    generation: int


def get_rows_snapshot(session: Session) -> RowsCacheSnapshot:
    """Return rows and age from the same cache generation.

    Refresh is serialized with readers so a caller cannot pair old rows with a
    newer generation's build time (or vice versa).
    """
    with _cache_lock:
        rows = _cache.get("rows")
        built_at = float(_cache.get("built_at", 0.0))
        if rows is None or (time.time() - built_at) >= _CACHE_TTL:
            refresh_rows_cache(session)
            rows = _cache["rows"]
            built_at = float(_cache["built_at"])
        return RowsCacheSnapshot(
            rows=rows,
            age_seconds=max(0.0, time.time() - built_at),
            generation=int(_cache.get("generation", 0)),
        )


def get_rows(session: Session) -> list[dict]:
    """Cached rows for read endpoints. Rebuilds only if the cache is cold/stale."""
    return get_rows_snapshot(session).rows


def refresh_rows_cache(session: Session) -> list[dict]:
    global _cache
    with _cache_lock:
        rows = build_rows(session)
        _cache = {
            "rows": rows,
            "built_at": time.time(),
            "generation": int(_cache.get("generation", 0)) + 1,
        }
        return rows


def cache_age_seconds() -> Optional[float]:
    with _cache_lock:
        if _cache.get("rows") is None:
            return None
        return max(0.0, time.time() - float(_cache.get("built_at", 0.0)))


# Retention lives in services/retention.py — it must run independently of a
# healthy collection, so it is not reachable from this module's hot read path.


def deactivate_stale_markets(session: Session, older_than_seconds: int) -> int:
    """Mark markets inactive once their newest snapshot is older than the cutoff.

    Delisted / halted instruments stop receiving snapshots but otherwise linger as
    active forever, ageing quietly in the universe. This drops them out. They are
    reactivated automatically if a venue lists them again (see the collector's
    `_ensure_markets`). Returns the number deactivated.
    """
    if older_than_seconds <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=older_than_seconds)
    latest = (
        select(MarketSnapshot.market_id, func.max(MarketSnapshot.timestamp).label("mt"))
        .group_by(MarketSnapshot.market_id)
        .subquery()
    )
    stale_ids = [
        row[0]
        for row in session.execute(
            sa_select(latest.c.market_id).where(latest.c.mt < cutoff)
        ).all()
    ]
    if not stale_ids:
        return 0
    result = session.execute(
        sa_update(Market)
        .where(Market.id.in_(stale_ids), Market.is_active == True)  # noqa: E712
        .values(is_active=False)
    )
    session.commit()
    return result.rowcount or 0
