"""Venue comparison + best-venue routing.

Given the in-memory market rows (queries.get_rows), group same-asset markets
across venues, score each for execution, rank them, and produce the "where should
I trade it?" answer: a best venue, a plain-English summary, per-venue reasons,
and trade links. Also builds the pre-trade execution-preview panel.

Language stays descriptive (venue option / execution path / risk warning), never
buy/sell/long/short-now — this is routing intelligence, not advice.
"""
from __future__ import annotations

from typing import Optional

from .asset_normalizer import canonical_base_asset
from .execution_scoring import execution_confidence, score_options, total_depth
from .opportunities import risk_level
from .trade_links import resolve_trade_link


def group_for_asset(rows: list[dict], base_asset: str) -> list[dict]:
    """All market rows whose canonical base asset matches `base_asset`."""
    target = canonical_base_asset(base_asset)
    return [
        r
        for r in rows
        if canonical_base_asset(r.get("symbol", ""), r.get("base_asset")) == target
    ]


def _venue_reason(opt: dict) -> str:
    """Terse, metric-led note on why this venue ranks where it does."""
    parts: list[str] = []
    spread_sc = opt.get("spread_score")
    depth_sc = opt.get("depth_score")
    liq = opt.get("liquidity_score")
    afr = opt.get("annualized_funding")

    if spread_sc is not None:
        parts.append("tightest spread" if spread_sc >= 66 else "wider spread" if spread_sc <= 33 else "competitive spread")
    if depth_sc is not None and depth_sc >= 66:
        parts.append("deep book")
    elif liq is not None and liq >= 66:
        parts.append("strong liquidity")
    elif liq is not None and liq <= 33:
        parts.append("thinner liquidity")
    if afr is not None:
        if abs(afr) >= 0.5:
            parts.append("funding stretched")
        else:
            parts.append("moderate funding")
    if opt.get("stale"):
        parts.append("data delayed")

    if not parts:
        return "Limited data available for this venue."
    head = parts[0][0].upper() + parts[0][1:]
    return ", ".join([head] + parts[1:3]) + "."


def _to_option(opt: dict, rank: int, venue_count: Optional[int] = None) -> dict:
    link = resolve_trade_link(opt.get("venue_slug", ""), opt.get("symbol", ""), opt.get("base_asset"))
    low_conf, conf_note = execution_confidence(opt, venue_count)
    return {
        "rank": rank,
        "market_id": opt["market_id"],
        "venue": opt["venue"],
        "venue_slug": opt["venue_slug"],
        "symbol": opt["symbol"],
        "execution_score": opt.get("execution_score"),
        "quality_score": opt.get("quality_score"),
        "interest_score": opt.get("interest_score"),
        "spread_bps": opt.get("spread_bps"),
        "funding_rate": opt.get("funding_rate"),
        "annualized_funding": opt.get("annualized_funding"),
        "open_interest_usd": opt.get("open_interest_usd"),
        "volume_24h": opt.get("volume_24h"),
        "basis_bps": opt.get("basis_bps"),
        "risk_level": risk_level(opt.get("risk_score")),
        "stale": opt.get("stale", False),
        "low_confidence": low_conf,
        "confidence_note": conf_note,
        "trade_url": link["trade_url"],
        "is_deep_link": link["is_deep_link"],
        "reason": _venue_reason(opt),
    }


def _route_sort_key(r: dict) -> tuple:
    """Routing order: live before stale, higher execution score first.

    Unscored rows sink last so a venue we can't evaluate never routes a trade.
    """
    return (
        r.get("execution_score") is None,
        bool(r.get("stale")),
        -(r.get("execution_score") or 0),
    )


def _ranked_options(rows: list[dict], base_asset: str) -> list[dict]:
    """Score + sort same-asset venues: live first, higher execution score first."""
    group = group_for_asset(rows, base_asset)
    scored = score_options(group)
    scored.sort(key=_route_sort_key)
    return scored


def build_venue_comparison(
    rows: list[dict], base_asset: str, selected_market_id: Optional[str] = None
) -> dict:
    """Full comparison payload for an asset across venues."""
    base = canonical_base_asset(base_asset)
    scored = _ranked_options(rows, base)
    n = len(scored)
    options = [_to_option(o, i + 1, venue_count=n) for i, o in enumerate(scored)]

    best = options[0] if options and options[0].get("execution_score") is not None else None
    if best is not None:
        summary = (
            f"{best['venue']} is currently the cleanest venue for {base} based on "
            "spread, depth, quality score, and funding sanity."
        )
    elif options:
        summary = f"Cross-venue execution data for {base} is limited right now; verify on the venue before trading."
    else:
        summary = f"No live venues found for {base}."

    return {
        "base_asset": base,
        "selected_market_id": selected_market_id,
        "best_market_id": best["market_id"] if best else None,
        "best_venue": best["venue"] if best else None,
        "summary": summary,
        "venues": options,
    }


def best_venues_map(rows: list[dict], asset_class: Optional[str] = None) -> list[dict]:
    """Best venue per base asset across the whole universe, in one pass.

    Powers the feed's "Trade on best venue" action: instead of N per-row
    comparison calls, the feed fetches this once and looks each row up by its
    canonical base asset. Every asset (even single-venue ones) gets an entry, so
    the feed can always resolve a best-venue link without a fallback round-trip.
    """
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if asset_class and r.get("asset_class", "crypto") != asset_class:
            continue
        key = canonical_base_asset(r.get("symbol", ""), r.get("base_asset"))
        if key:
            groups.setdefault(key, []).append(r)

    out: list[dict] = []
    for base, group in groups.items():
        scored = score_options(group)
        scored.sort(key=_route_sort_key)
        best = scored[0]
        link = resolve_trade_link(best.get("venue_slug", ""), best.get("symbol", ""), best.get("base_asset"))
        low_conf, conf_note = execution_confidence(best, len(group))
        out.append(
            {
                "base_asset": base,
                "market_id": best["market_id"],
                "venue": best["venue"],
                "venue_slug": best["venue_slug"],
                "symbol": best["symbol"],
                "execution_score": best.get("execution_score"),
                "venue_count": len(group),
                "low_confidence": low_conf,
                "confidence_note": conf_note,
                "trade_url": link["trade_url"],
                "is_deep_link": link["is_deep_link"],
            }
        )
    return out


def list_asset_venues(rows: list[dict], base_asset: str) -> dict:
    """Every venue carrying the asset, ranked by execution score (lighter shape)."""
    base = canonical_base_asset(base_asset)
    scored = _ranked_options(rows, base)
    n = len(scored)
    return {
        "base_asset": base,
        "venue_count": n,
        "venues": [_to_option(o, i + 1, venue_count=n) for i, o in enumerate(scored)],
    }


# ---------------------------------------------------------------------------
# Pre-trade execution preview (intelligence panel, NOT an order ticket)
# ---------------------------------------------------------------------------
def _slippage_note(opt: dict) -> str:
    depth = total_depth(opt)
    spread = opt.get("spread_bps")
    if depth is None and spread is None:
        return "Order book depth is unknown for this venue — verify liquidity on the venue."
    if opt.get("depth_score") is not None and opt["depth_score"] >= 60:
        return "Liquidity is strong within 10 bps based on current order book depth."
    if opt.get("depth_score") is not None and opt["depth_score"] <= 33:
        return "Near-touch depth is thin; larger size may slip. Check the book before sizing."
    return "Order book depth is moderate within 10 bps; size accordingly."


def _funding_note(opt: dict) -> str:
    afr = opt.get("annualized_funding")
    fr = opt.get("funding_rate")
    if afr is None and fr is None:
        return "Funding is unknown for this venue."
    if afr is not None and abs(afr) >= 0.5:
        side = "positive" if (fr or 0) >= 0 else "negative"
        return f"Funding is {side} and extreme — a crowding/cost signal to weigh before entry."
    side = "positive" if (fr or 0) >= 0 else "negative"
    return f"Funding is {side} but not extreme."


def _liquidity_note(opt: dict) -> str:
    spread = opt.get("spread_bps")
    if spread is None:
        return "Spread is unknown for this venue."
    if spread <= 5:
        return "Spread is tight and order book depth is healthy."
    if spread >= 25:
        return "Spread is wide; execution cost is higher here."
    return "Spread is moderate."


def _crowding_note(opt: dict) -> str:
    tags = opt.get("status_tags") or []
    fr = opt.get("funding_rate")
    oi_chg = opt.get("oi_change_pct")
    if "Crowded Longs" in tags or (fr and fr > 0 and (oi_chg or 0) > 0):
        return "Longs may be becoming crowded based on positive funding and rising OI."
    if "Crowded Shorts" in tags or (fr and fr < 0 and (oi_chg or 0) > 0):
        return "Shorts may be becoming crowded based on negative funding and rising OI."
    return "No strong crowding signal in funding or open interest right now."


def _warnings(opt: dict) -> list[str]:
    out: list[str] = []
    tags = opt.get("status_tags") or []
    fr = opt.get("funding_rate")
    oi_chg = opt.get("oi_change_pct")
    if fr and fr > 0:
        out.append("Funding is positive")
    if fr and fr < 0:
        out.append("Funding is negative")
    if oi_chg is not None and oi_chg >= 10:
        out.append("OI is expanding quickly")
    if "Wide Spread" in tags:
        out.append("Spread is wide")
    if "Thin Liquidity" in tags:
        out.append("Liquidity is thin")
    if "High Volatility" in tags:
        out.append("Volatility is elevated")
    if opt.get("stale"):
        out.append("Data is delayed — verify on venue")
    return out


def build_execution_preview(row: dict) -> dict:
    """Pre-trade intelligence panel for a single market (already execution-scored)."""
    # Ensure execution score/components exist even if a bare row is passed in.
    if "execution_score" not in row:
        row = score_options([row])[0]
    link = resolve_trade_link(row.get("venue_slug", ""), row.get("symbol", ""), row.get("base_asset"))
    # Single-market context, so venue_count is unknown (None); confidence rests on
    # this market's own freshness/reliability/book.
    low_conf, conf_note = execution_confidence(row, None)
    return {
        "market_id": row["market_id"],
        "symbol": row["symbol"],
        "venue": row["venue"],
        "execution_score": row.get("execution_score"),
        "risk_level": risk_level(row.get("risk_score")),
        "stale": row.get("stale", False),
        "low_confidence": low_conf,
        "confidence_note": conf_note,
        "estimated_slippage_note": _slippage_note(row),
        "funding_note": _funding_note(row),
        "liquidity_note": _liquidity_note(row),
        "crowding_note": _crowding_note(row),
        "warnings": _warnings(row),
        "trade_url": link["trade_url"],
        "is_deep_link": link["is_deep_link"],
    }
