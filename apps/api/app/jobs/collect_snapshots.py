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
from datetime import datetime, timedelta, timezone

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
from ..services import queries as Q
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
    # Reactivate any market the venue lists again after it was deactivated for
    # going stale (see queries.deactivate_stale_markets) — relistings self-heal.
    reactivate = [
        existing[nm.symbol]
        for nm in nmarkets
        if nm.symbol in existing and not existing[nm.symbol].is_active
    ]
    if reactivate:
        for m in reactivate:
            m.is_active = True
        session.add_all(reactivate)
        session.commit()
    return existing


def _prev_values(session: Session, market_ids: list[int]) -> dict[int, tuple]:
    """Baseline (open_interest, volume_24h) per market for the change signals.

    The baseline is the snapshot ~`change_window_seconds` old (a fixed horizon),
    NOT simply the previous row — otherwise on a 30s fast pass "OI change" would
    mean "change since 30s ago" and the same per-cycle noise would drive the
    ranking. Markets without enough history are absent (treated as "no change").
    """
    return Q.windowed_prev_values(session, settings.change_window_seconds, market_ids)


def _latest_orderbooks(session: Session, market_ids: list[int]) -> dict[int, object]:
    """Latest persisted order-book row per market, in one query.

    Used to carry the book forward on a ticker-only (fast) pass: scoring then
    keeps real spread/depth/imbalance instead of nulling liquidity every fast
    cycle, which otherwise made quality scores sawtooth between passes.
    """
    if not market_ids:
        return {}
    OB = OrderbookSnapshot
    rn = func.row_number().over(
        partition_by=OB.market_id, order_by=OB.timestamp.desc()
    ).label("rn")
    sub = select(
        OB.market_id.label("market_id"),
        OB.best_bid.label("best_bid"),
        OB.best_ask.label("best_ask"),
        OB.spread_bps.label("spread_bps"),
        OB.depth_10bps_bid.label("depth_10bps_bid"),
        OB.depth_10bps_ask.label("depth_10bps_ask"),
        OB.depth_50bps_bid.label("depth_50bps_bid"),
        OB.depth_50bps_ask.label("depth_50bps_ask"),
        OB.orderbook_imbalance.label("orderbook_imbalance"),
        rn,
    ).where(OB.market_id.in_(market_ids)).subquery()
    out: dict[int, object] = {}
    for row in session.execute(sa_select(sub).where(sub.c.rn == 1)).all():
        out[row.market_id] = row
    return out


def _latest_metric_scores(session: Session, market_ids: list[int]) -> dict[int, tuple]:
    """Latest (quality_score, interest_score) per market — the EMA baseline."""
    if not market_ids:
        return {}
    SC = MetricScore
    rn = func.row_number().over(
        partition_by=SC.market_id, order_by=SC.timestamp.desc()
    ).label("rn")
    sub = select(
        SC.market_id.label("market_id"),
        SC.quality_score.label("quality_score"),
        SC.interest_score.label("interest_score"),
        rn,
    ).where(SC.market_id.in_(market_ids)).subquery()
    out: dict[int, tuple] = {}
    for row in session.execute(sa_select(sub).where(sub.c.rn == 1)).all():
        out[row.market_id] = (row.quality_score, row.interest_score)
    return out


def _standing_alert_keys(session: Session, market_ids: list[int], within_seconds: int) -> set:
    """(market_id, alert_type) pairs already alerted inside the dedupe window.

    One query for the whole universe — an existence check per market per tag would
    add thousands of round-trips to every pass.
    """
    if not market_ids or within_seconds <= 0:
        return set()
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=within_seconds)
    rows = session.execute(
        sa_select(MarketAlert.market_id, MarketAlert.alert_type).where(
            MarketAlert.market_id.in_(market_ids), MarketAlert.timestamp >= cutoff
        )
    ).all()
    return {(r.market_id, r.alert_type) for r in rows}


def _ema(new, prev, alpha: float):
    """Exponential blend. Carries the previous value through a missing new score,
    and adopts the new score directly when there's no history yet."""
    if new is None:
        return prev
    if prev is None:
        return new
    return alpha * new + (1 - alpha) * prev


def _recent_prices_batch(
    session: Session, market_ids: list[int], limit: int = 30
) -> dict[int, list[tuple]]:
    """Last `limit` (timestamp, mark_price) points per market (chronological).

    Timestamps are carried so realized volatility can be time-normalized — the
    fast/full passes sample at different intervals, so untimed prices would make
    the vol percentile cadence-dependent and untrustworthy.
    """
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
        sa_select(sub.c.market_id, sub.c.mark_price, sub.c.timestamp)
        .where(sub.c.rn <= limit)
        .order_by(sub.c.market_id, sub.c.timestamp.asc())
    ).all()
    out: dict[int, list[tuple]] = {}
    for r in rows:
        if r.mark_price is not None:
            out.setdefault(r.market_id, []).append((r.timestamp, r.mark_price))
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

            # Resolving, building and writing a venue's rows is blocking work on
            # a hot path that runs every pass; keep it off the event loop for the
            # same reason as scoring below.
            venue_markets, seen_delta, venue_staged, venue_errors = await asyncio.to_thread(
                _persist_venue, adapter, nmarkets, snap_by_symbol,
            )
            markets_seen += seen_delta
            snapshots_written += venue_markets
            staged.extend(venue_staged)
            errors.extend(venue_errors)

            venue_status[adapter.venue_slug] = {
                "ok": venue_markets > 0,
                "markets": venue_markets,
                "mock": bool(used_fallback),
            }

    # Scoring plus its writes are blocking and run on every pass; keep them off
    # the event loop so collection never stalls in-flight requests.
    scored = await asyncio.to_thread(_score_and_persist, staged)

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


def _persist_venue(adapter, nmarkets, snap_by_symbol) -> tuple[int, int, list, list]:
    """Resolve, build and persist one venue's snapshot rows.

    Returns (venue_markets, markets_seen_delta, staged_rows, errors). Extracted
    from collect_once so it can run in a worker thread: every statement here is
    blocking, and it previously ran inline on the event loop.
    """
    markets_seen_delta = 0
    staged: list[tuple] = []
    errors: list[str] = []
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
        # Last known book per market, to carry forward when this pass has no
        # fresh book (fast pass, or a market outside the depth top-N).
        ob_prev_map = _latest_orderbooks(session, ids)

        venue_ms: list[MarketSnapshot] = []
        venue_ob: list[OrderbookSnapshot] = []
        for nm in live_markets:
            snap = snap_by_symbol.get(nm.symbol)
            market = markets_map.get(nm.symbol)
            if snap is None or market is None:
                continue
            markets_seen_delta += 1
            venue_markets += 1

            prev_oi, prev_vol, _prev_price = prev_map.get(market.id, (None, None, None))
            prices = list(prices_map.get(market.id, []))

            ms, ob = NORM.to_rows(snap, market.id)
            venue_ms.append(ms)
            # Only write an order-book row when we actually have a book;
            # otherwise (fast pass, or markets outside the depth top-N) the
            # most recent spread/depth is preserved rather than nulled.
            has_fresh_book = snap.best_bid is not None and snap.best_ask is not None
            if has_fresh_book:
                venue_ob.append(ob)
                eff_ob = ob
            else:
                # Carry the last persisted book forward so scoring keeps real
                # liquidity/spread/imbalance instead of dropping it this pass.
                # Falls back to the (empty) fresh row when we've never had a
                # book for this market, which correctly reads as "no book".
                eff_ob = ob_prev_map.get(market.id) or ob

            completeness = NORM.data_completeness(snap, eff_ob)
            if snap.mark_price is not None:
                # (timestamp, price) so realized vol is time-normalized.
                prices = prices + [(ms.timestamp, snap.mark_price)]
            feat = NORM.build_features(
                market.id, nm.symbol, ms, eff_ob, completeness, prev_oi, prev_vol, prices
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
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            errors.append(f"{adapter.venue_slug}: persist failed: {exc}")
            venue_markets = 0

    return venue_markets, markets_seen_delta, staged, errors



def _score_and_persist(staged: list[tuple]) -> int:
    """Score every staged market and persist scores plus newly-raised alerts.

    Extracted from collect_once so it can run in a worker thread: it is pure
    blocking work (percentile scoring over the whole universe, then a bulk of
    inserts and one commit) and previously ran inline on the event loop.
    """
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
        # EMA-smooth the headline scores against each market's last published score
        # so they don't flicker as the percentile cohort shifts each pass. Done
        # BEFORE tags/explanation so the "Hot" tag and copy match the shown score.
        prev_scores = _latest_metric_scores(session, [sc.market_id for sc in scores])
        standing = _standing_alert_keys(
            session, [sc.market_id for sc in scores], settings.alert_dedupe_seconds
        )
        alpha = settings.score_smoothing_alpha
        for sc in scores:
            pq, pi = prev_scores.get(sc.market_id, (None, None))
            sc.quality_score = _ema(sc.quality_score, pq, alpha)
            sc.interest_score = _ema(sc.interest_score, pi, alpha)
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

            # Simple alerting derived from tags. Only fires on a newly-raised tag:
            # a standing condition re-inserted every pass is write amplification,
            # not an alert (see settings.alert_dedupe_seconds).
            for tag, sev in (("Hot", "info"), ("Basis Divergence", "warning"), ("Thin Liquidity", "warning")):
                if tag in tags and (sc.market_id, tag) not in standing:
                    session.add(
                        MarketAlert(
                            market_id=sc.market_id,
                            alert_type=tag,
                            severity=sev,
                            message=f"{sym_for(feat)} flagged: {tag}",
                            metadata_json="{}",
                        )
                    )
                    standing.add((sc.market_id, tag))
        session.commit()
    return scored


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
