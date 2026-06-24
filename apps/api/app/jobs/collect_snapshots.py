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

import asyncio
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import func
from sqlalchemy import select as sa_select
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


async def _retry(coro_factory, attempts: int = 3, base_delay: float = 0.75):
    """Retry an async call a few times with linear backoff.

    Venue APIs behind Cloudflare/proxies throw transient errors from datacenter
    IPs (e.g. 522, read timeouts). A couple of retries recover those blips so a
    venue isn't needlessly marked degraded; a genuinely-blocked venue still fails
    fast enough (a few seconds) and gets skipped by the trust guard.
    """
    last: Exception | None = None
    for i in range(attempts):
        try:
            return await coro_factory()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i < attempts - 1:
                await asyncio.sleep(base_delay * (i + 1))
    raise last  # type: ignore[misc]


async def _fetch(primary, fallback):
    """Try the primary (proxied) call with retries; on persistent failure fall
    back to a direct (no-proxy) call. This lets venues that don't actually need
    the proxy self-heal when the proxy is down (e.g. expired creds -> 407),
    instead of the whole feed freezing on a single point of failure.
    """
    try:
        return await _retry(primary, attempts=2)
    except Exception:  # noqa: BLE001
        if fallback is None:
            raise
        return await _retry(fallback, attempts=2)


def _upsert_venue(session: Session, slug: str, name: str, vtype: str, base_url: str) -> Venue:
    venue = session.exec(select(Venue).where(Venue.slug == slug)).first()
    if venue is None:
        venue = Venue(slug=slug, name=name, type=vtype, base_url=base_url, is_active=True)
        session.add(venue)
        session.commit()
        session.refresh(venue)
    return venue


def _ensure_markets(session: Session, venue_id: int, nmarkets: list) -> dict[str, Market]:
    """Resolve every symbol to a Market in a handful of queries (not one per
    symbol). New symbols are bulk-inserted, then re-queried for their PKs. This
    matters on a networked DB where per-row round-trips dominate collection time.
    """
    existing = {
        m.symbol: m
        for m in session.exec(select(Market).where(Market.venue_id == venue_id)).all()
    }
    new = [
        Market(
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
        for nm in nmarkets
        if nm.symbol not in existing
    ]
    if new:
        session.bulk_save_objects(new)
        session.commit()
        existing = {
            m.symbol: m
            for m in session.exec(select(Market).where(Market.venue_id == venue_id)).all()
        }
    return existing


def _prev_values(session: Session, market_ids: list[int]) -> dict[int, tuple]:
    """Latest (open_interest, volume_24h) per market in one query — for the
    change-vs-previous signals — instead of an N+1 select per market."""
    if not market_ids:
        return {}
    MS = MarketSnapshot
    rn = func.row_number().over(
        partition_by=MS.market_id, order_by=MS.timestamp.desc()
    ).label("rn")
    sub = select(
        MS.market_id.label("market_id"),
        MS.open_interest.label("open_interest"),
        MS.volume_24h.label("volume_24h"),
        rn,
    ).where(MS.market_id.in_(market_ids)).subquery()
    out: dict[int, tuple] = {}
    for row in session.execute(sa_select(sub).where(sub.c.rn == 1)).all():
        out[row.market_id] = (row.open_interest, row.volume_24h)
    return out


def _recent_prices_batch(
    session: Session, market_ids: list[int], limit: int = 30
) -> dict[int, list[float]]:
    """Last `limit` mark prices per market (chronological) in one query."""
    if not market_ids:
        return {}
    MS = MarketSnapshot
    rn = func.row_number().over(
        partition_by=MS.market_id, order_by=MS.timestamp.desc()
    ).label("rn")
    sub = select(
        MS.market_id.label("market_id"),
        MS.mark_price.label("mark_price"),
        MS.timestamp.label("timestamp"),
        rn,
    ).where(MS.market_id.in_(market_ids)).subquery()
    rows = session.execute(
        sa_select(sub.c.market_id, sub.c.mark_price)
        .where(sub.c.rn <= limit)
        .order_by(sub.c.market_id, sub.c.timestamp.asc())
    ).all()
    out: dict[int, list[float]] = {}
    for r in rows:
        if r.mark_price is not None:
            out.setdefault(r.market_id, []).append(r.mark_price)
    return out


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

    base_kwargs: dict = {"timeout": settings.http_timeout_seconds}
    proxy = _build_proxy_url()
    proxied_kwargs = {**base_kwargs, "proxy": proxy} if proxy else base_kwargs
    # A second, always-direct client backs the proxy: if the proxy fails, venues
    # that don't need it fall back to a direct connection instead of going dark.
    async with httpx.AsyncClient(**proxied_kwargs) as client, \
            httpx.AsyncClient(**base_kwargs) as direct_client:
        adapters = get_adapters(settings.venue_list, client)
        direct_adapters = (
            get_adapters(settings.venue_list, direct_client) if proxy else [None] * len(adapters)
        )
        if not adapters:
            errors.append("no adapters enabled")

        for adapter, direct in zip(adapters, direct_adapters):
            used_fallback = False
            try:
                nmarkets = await _fetch(
                    adapter.fetch_markets,
                    getattr(direct, "fetch_markets", None),
                )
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
                    snaps = await _fetch(
                        lambda: adapter.fetch_snapshots(nmarkets, ob_top_n),
                        (lambda: direct.fetch_snapshots(nmarkets, ob_top_n)) if direct else None,
                    )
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

                # Resolve all markets and the previous-cycle values in a few
                # set-based queries instead of an N+1 select per market — the
                # round-trip count is what makes collection slow on a networked DB.
                live_markets = [nm for nm in nmarkets if snap_by_symbol.get(nm.symbol)]
                markets_map = _ensure_markets(session, venue.id, live_markets)
                ids = [markets_map[nm.symbol].id for nm in live_markets if nm.symbol in markets_map]
                prev_map = _prev_values(session, ids)
                prices_map = _recent_prices_batch(session, ids)

                venue_ms: list[MarketSnapshot] = []
                venue_ob: list[OrderbookSnapshot] = []
                for nm in live_markets:
                    snap = snap_by_symbol.get(nm.symbol)
                    market = markets_map.get(nm.symbol)
                    if snap is None or market is None:
                        continue
                    markets_seen += 1
                    venue_markets += 1

                    prev_oi, prev_vol = prev_map.get(market.id, (None, None))
                    prices = list(prices_map.get(market.id, []))

                    ms, ob = NORM.to_rows(snap, market.id)
                    venue_ms.append(ms)
                    # Only write an order-book row when we actually have a book;
                    # otherwise (fast pass, or markets outside the depth top-N) the
                    # most recent spread/depth is preserved rather than nulled.
                    if snap.best_bid is not None and snap.best_ask is not None:
                        venue_ob.append(ob)

                    completeness = NORM.data_completeness(snap)
                    if snap.mark_price is not None:
                        prices = prices + [snap.mark_price]
                    feat = NORM.build_features(
                        market.id, nm.symbol, ms, ob, completeness, prev_oi, prev_vol, prices
                    )
                    staged.append(
                        (feat, adapter.venue_name, nm.base_asset,
                         getattr(nm, "asset_class", "crypto"))
                    )

                # Bulk-insert the whole venue's snapshots in one round trip each,
                # then a single commit. A bad venue rolls back on its own without
                # aborting the rest of the collection.
                try:
                    if venue_ms:
                        session.bulk_save_objects(venue_ms)
                    if venue_ob:
                        session.bulk_save_objects(venue_ob)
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
