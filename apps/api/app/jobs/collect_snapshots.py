"""End-to-end collection job.

Flow:
  1. For each enabled connector: fetch markets, upsert venue + markets.
  2. Fetch a normalized snapshot per market (live; fallback to mock on failure).
  3. Persist market + orderbook snapshots with derived fields.
  4. Build cross-sectional features (using history for OI/volume change & vol).
  5. Score the whole universe, generate explanations + tags + alerts, persist.

Designed to be safe to run repeatedly. Missing data never aborts the job.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx
from sqlmodel import Session, select

from ..collectors.base import NormalizedSnapshot, get_adapters
from ..config import settings
from ..database import engine
from ..models import (
    Market,
    MarketAlert,
    MarketSnapshot,
    MetricScore,
    OrderbookSnapshot,
    Venue,
)
from ..services import explanations as EXP
from ..services import fallback as FB
from ..services import normalizer as NORM
from ..services.scoring import MarketFeatures, score_universe


def _upsert_venue(session: Session, slug: str, name: str, vtype: str, base_url: str) -> Venue:
    venue = session.exec(select(Venue).where(Venue.slug == slug)).first()
    if venue is None:
        venue = Venue(slug=slug, name=name, type=vtype, base_url=base_url, is_active=True)
        session.add(venue)
        session.commit()
        session.refresh(venue)
    return venue


def _upsert_market(session: Session, venue_id: int, nm) -> Market:
    market = session.exec(
        select(Market).where(Market.venue_id == venue_id, Market.symbol == nm.symbol)
    ).first()
    if market is None:
        market = Market(
            venue_id=venue_id,
            symbol=nm.symbol,
            base_asset=nm.base_asset,
            quote_asset=nm.quote_asset,
            market_type=nm.market_type,
            asset_class=getattr(nm, "asset_class", "crypto"),
            margin_asset=nm.margin_asset,
            contract_type=nm.contract_type,
            is_active=True,
        )
        session.add(market)
        session.flush()  # assign PK without committing; the venue commits once
    return market


def _prev_snapshot(session: Session, market_id: int) -> MarketSnapshot | None:
    return session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market_id)
        .order_by(MarketSnapshot.timestamp.desc())
    ).first()


def _build_proxy_url() -> str | None:
    """Assemble the collector proxy URL from settings.

    If proxy_username/password are set, they are URL-encoded and injected into the
    http_proxy host, so special characters (e.g. '=' in Decodo passwords) are safe.
    """
    base = settings.http_proxy.strip()
    if not base:
        return None
    if settings.proxy_username:
        from urllib.parse import quote, urlsplit, urlunsplit

        if "://" not in base:
            base = "http://" + base
        parts = urlsplit(base)
        user = quote(settings.proxy_username, safe="")
        pwd = quote(settings.proxy_password, safe="")
        host = parts.hostname or ""
        netloc = f"{user}:{pwd}@{host}"
        if parts.port:
            netloc += f":{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return base


def _recent_prices(session: Session, market_id: int, limit: int = 30) -> list[float]:
    rows = session.exec(
        select(MarketSnapshot.mark_price)
        .where(MarketSnapshot.market_id == market_id)
        .order_by(MarketSnapshot.timestamp.desc())
        .limit(limit)
    ).all()
    prices = [p for p in rows if p is not None]
    prices.reverse()  # chronological
    return prices


async def collect_once(include_orderbook: bool = True) -> dict:
    """Run one collection pass.

    include_orderbook=True is the full pass (bulk tickers + per-symbol order books
    + scoring). include_orderbook=False is the fast pass: bulk tickers only (price,
    funding, OI, volume) with no per-symbol depth calls — cheap enough to run every
    ~30s so the live ranking actually tracks fast moves. Order-book rows aren't
    overwritten on a fast pass, so the most recent spread/depth is preserved.
    """
    start = time.time()
    errors: list[str] = []
    markets_seen = 0
    snapshots_written = 0
    # Per-venue outcome so callers (and /health) can tell live from degraded.
    venue_status: dict[str, dict] = {}

    # Holds (market_db_id, symbol, venue_name, base_asset, ms, ob, completeness, prev_oi, prev_vol, prices)
    staged: list[tuple] = []

    client_kwargs: dict = {"timeout": settings.http_timeout_seconds}
    proxy = _build_proxy_url()
    if proxy:
        client_kwargs["proxy"] = proxy
    async with httpx.AsyncClient(**client_kwargs) as client:
        adapters = get_adapters(settings.venue_list, client)
        if not adapters:
            errors.append("no adapters enabled")

        for adapter in adapters:
            used_fallback = False
            try:
                nmarkets = await adapter.fetch_markets()
                if not nmarkets:
                    raise RuntimeError("no markets returned")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{adapter.venue_slug}.fetch_markets: {type(exc).__name__}: {exc}")
                nmarkets = FB.fallback_markets(adapter.venue_slug)
                used_fallback = True

            # Optional cap per venue (0 = list every pair).
            if settings.max_markets_per_venue and settings.max_markets_per_venue > 0:
                nmarkets = nmarkets[: settings.max_markets_per_venue]

            try:
                if used_fallback:
                    snaps = FB.fallback_snapshots(adapter.venue_slug)
                else:
                    ob_top_n = settings.orderbook_top_n if include_orderbook else None
                    snaps = await adapter.fetch_snapshots(nmarkets, ob_top_n)
                    live = [s for s in snaps if not s.errors or s.errors != ["FALLBACK_MOCK_DATA"]]
                    if not any(s.mark_price for s in live):
                        raise RuntimeError("no live prices")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{adapter.venue_slug}.fetch_snapshots: {type(exc).__name__}: {exc}")
                snaps = FB.fallback_snapshots(adapter.venue_slug)
                used_fallback = True

            # TRUST GUARD: never persist fabricated prices in production. A venue
            # with no live data is skipped (and reported degraded) unless mock
            # fallback is explicitly enabled for local development.
            if used_fallback and not settings.allow_mock_fallback:
                errors.append(f"{adapter.venue_slug}: SKIPPED — no live data (mock disabled)")
                venue_status[adapter.venue_slug] = {
                    "ok": False,
                    "markets": 0,
                    "reason": "no live data",
                }
                continue
            if used_fallback:
                errors.append(f"{adapter.venue_slug}: USING FALLBACK MOCK DATA (dev)")

            snap_by_symbol: dict[str, NormalizedSnapshot] = {s.symbol: s for s in snaps}

            venue_markets = 0
            with Session(engine) as session:
                venue = _upsert_venue(
                    session,
                    adapter.venue_slug,
                    adapter.venue_name,
                    adapter.venue_type,
                    adapter.base_url,
                )
                for nm in nmarkets:
                    snap = snap_by_symbol.get(nm.symbol)
                    if snap is None:
                        continue
                    market = _upsert_market(session, venue.id, nm)
                    markets_seen += 1
                    venue_markets += 1

                    # prev_* read the previous cycle's committed data (this cycle's
                    # rows are only flushed, not yet committed).
                    prev = _prev_snapshot(session, market.id)
                    # Contract-unit OI so change reflects positioning, not price.
                    prev_oi = prev.open_interest if prev else None
                    prev_vol = prev.volume_24h if prev else None
                    prices = _recent_prices(session, market.id)

                    ms, ob = NORM.to_rows(snap, market.id)
                    session.add(ms)
                    # Only write an order-book row when we actually have a book;
                    # otherwise (fast pass, or markets outside the depth top-N) the
                    # most recent spread/depth is preserved rather than nulled.
                    if snap.best_bid is not None and snap.best_ask is not None:
                        session.add(ob)

                    completeness = NORM.data_completeness(snap)
                    if snap.mark_price is not None:
                        prices = prices + [snap.mark_price]
                    # Build features now, while the ORM rows are still readable
                    # pre-commit (commit expires them).
                    feat = NORM.build_features(
                        market.id, nm.symbol, ms, ob, completeness, prev_oi, prev_vol, prices
                    )
                    staged.append(
                        (feat, adapter.venue_name, nm.base_asset,
                         getattr(nm, "asset_class", "crypto"))
                    )

                # One commit per venue instead of one per market: turns thousands
                # of transactions per cycle into ~one-per-venue. A bad venue rolls
                # back on its own without aborting the whole collection.
                try:
                    session.commit()
                    snapshots_written += venue_markets
                except Exception as exc:  # noqa: BLE001
                    session.rollback()
                    errors.append(f"{adapter.venue_slug}: persist failed: {exc}")
                    venue_markets = 0

            venue_status[adapter.venue_slug] = {
                "ok": venue_markets > 0,
                "markets": venue_markets,
                "mock": bool(used_fallback),
            }

    # ---- Score per asset class (percentiles must compare like with like) ----
    # Pre-IPO markets are thin and new; ranking them against thousands of deep
    # crypto perps would make their scores meaningless, so each asset_class is
    # scored against its own cohort.
    features_by_class: dict[str, list[MarketFeatures]] = {}
    meta: dict[int, tuple] = {}
    for (feat, venue_name, base, asset_class) in staged:
        features_by_class.setdefault(asset_class, []).append(feat)
        meta[feat.market_id] = (venue_name, base, feat)

    scores: list = []
    for cohort in features_by_class.values():
        scores.extend(score_universe(cohort))
    scored = 0
    with Session(engine) as session:
        for sc in scores:
            venue_name, base, feat = meta[sc.market_id]
            tags = EXP.build_status_tags(feat, sc)
            explanation = EXP.build_explanation(feat, sc, venue_name, base)
            row = MetricScore(
                market_id=sc.market_id,
                liquidity_score=sc.liquidity_score,
                activity_score=sc.activity_score,
                positioning_score=sc.positioning_score,
                funding_score=sc.funding_score,
                volatility_score=sc.volatility_score,
                structure_score=sc.structure_score,
                risk_score=sc.risk_score,
                quality_score=sc.quality_score,
                interest_score=sc.interest_score,
                status_tags=",".join(tags),
                explanation=explanation,
            )
            session.add(row)
            scored += 1

            # Simple alerting derived from tags.
            for tag, sev in (("Hot", "info"), ("Basis Divergence", "warning"), ("Thin Liquidity", "warning")):
                if tag in tags:
                    session.add(
                        MarketAlert(
                            market_id=sc.market_id,
                            alert_type=tag,
                            severity=sev,
                            message=f"{sym_for(feat)} flagged: {tag}",
                            metadata_json="{}",
                        )
                    )
        session.commit()

    return {
        "ok": True,
        "venues": settings.venue_list,
        "venue_status": venue_status,
        "markets_seen": markets_seen,
        "snapshots_written": snapshots_written,
        "scored": scored,
        "errors": errors,
        "duration_seconds": round(time.time() - start, 2),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def sym_for(feat: MarketFeatures) -> str:
    return feat.symbol


def _run_cli() -> None:
    """Run the collector from the command line.

    Usage:
      python -m app.jobs.collect_snapshots            # one pass
      python -m app.jobs.collect_snapshots --loop 60  # every 60s (simple scheduler)
    """
    import argparse
    import asyncio
    import json
    import time as _time

    from ..database import init_db

    parser = argparse.ArgumentParser(description="purp.win snapshot collector")
    parser.add_argument(
        "--loop",
        type=int,
        default=0,
        metavar="SECONDS",
        help="run repeatedly every N seconds (0 = single pass)",
    )
    args = parser.parse_args()

    init_db()

    def once() -> None:
        result = asyncio.run(collect_once())
        print(json.dumps(result, indent=2))

    if args.loop > 0:
        print(f"[collector] scheduler started, interval={args.loop}s (Ctrl+C to stop)")
        while True:
            once()
            _time.sleep(args.loop)
    else:
        once()


if __name__ == "__main__":
    _run_cli()
