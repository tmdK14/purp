"""Venue comparison grouping, best-venue selection, and execution preview."""
from __future__ import annotations

from app.services.venue_comparison import (
    best_venues_map,
    build_execution_preview,
    build_venue_comparison,
    group_for_asset,
    list_asset_venues,
)


def _row(market_id, venue, slug, symbol, base, **over):
    base_row = {
        "market_id": market_id,
        "venue": venue,
        "venue_slug": slug,
        "symbol": symbol,
        "base_asset": base,
        "quality_score": 75.0,
        "interest_score": 70.0,
        "risk_score": 60.0,
        "liquidity_score": 70.0,
        "spread_bps": 3.0,
        "depth_10bps_bid": 5e5,
        "depth_10bps_ask": 5e5,
        "funding_rate": 0.0001,
        "annualized_funding": 0.1,
        "open_interest_usd": 5e8,
        "volume_24h": 1e9,
        "basis_bps": 1.0,
        "oi_change_pct": 5.0,
        "price": 100.0,
        "stale": False,
        "status_tags": [],
    }
    base_row.update(over)
    return base_row


def _universe():
    return [
        _row("hyperliquid:SOL-PERP", "Hyperliquid", "hyperliquid", "SOL-PERP", "SOL",
             spread_bps=1.5, depth_10bps_bid=2e6, depth_10bps_ask=2e6, liquidity_score=90.0),
        _row("bybit:SOLUSDT", "Bybit", "bybit", "SOLUSDT", "SOL",
             spread_bps=4.0, liquidity_score=70.0),
        _row("okx:SOL-USDT-SWAP", "OKX", "okx", "SOL-USDT-SWAP", "SOL",
             spread_bps=18.0, depth_10bps_bid=2e4, depth_10bps_ask=2e4, liquidity_score=40.0),
        # A different asset that must NOT be grouped with SOL.
        _row("bybit:ETHUSDT", "Bybit", "bybit", "ETHUSDT", "ETH"),
    ]


def test_groups_same_asset_across_venues():
    group = group_for_asset(_universe(), "SOL")
    venues = {r["venue_slug"] for r in group}
    assert venues == {"hyperliquid", "bybit", "okx"}  # ETH excluded


def test_best_venue_is_cleanest_execution():
    comp = build_venue_comparison(_universe(), "SOL", "bybit:SOLUSDT")
    assert comp["best_venue"] == "Hyperliquid"  # tightest spread + deepest book
    assert comp["best_market_id"] == "hyperliquid:SOL-PERP"
    assert comp["selected_market_id"] == "bybit:SOLUSDT"
    # Ranked, with trade links and reasons populated.
    assert comp["venues"][0]["rank"] == 1
    assert comp["venues"][0]["trade_url"].startswith("https://app.hyperliquid.xyz")
    assert comp["venues"][0]["reason"]
    assert "SOL" in comp["summary"]


def test_single_venue_does_not_crash():
    rows = [_row("bybit:SOLUSDT", "Bybit", "bybit", "SOLUSDT", "SOL")]
    comp = build_venue_comparison(rows, "SOL", "bybit:SOLUSDT")
    assert len(comp["venues"]) == 1
    assert comp["best_venue"] == "Bybit"
    # A lone venue is flagged low-confidence (nothing to compare against).
    assert comp["venues"][0]["low_confidence"] is True
    assert "single venue" in comp["venues"][0]["confidence_note"]


def test_multi_venue_best_is_high_confidence():
    comp = build_venue_comparison(_universe(), "SOL", None)
    assert comp["venues"][0]["low_confidence"] is False
    assert comp["venues"][0]["confidence_note"] == ""


def test_no_venues_for_asset_is_safe():
    comp = build_venue_comparison(_universe(), "DOGE", None)
    assert comp["venues"] == []
    assert comp["best_venue"] is None
    assert "DOGE" in comp["summary"]


def test_stale_venue_sorted_below_fresh():
    rows = [
        _row("bybit:SOLUSDT", "Bybit", "bybit", "SOLUSDT", "SOL", stale=True,
             spread_bps=0.5, liquidity_score=99.0),  # would win if not stale
        _row("hyperliquid:SOL-PERP", "Hyperliquid", "hyperliquid", "SOL-PERP", "SOL",
             spread_bps=2.0, liquidity_score=80.0),
    ]
    comp = build_venue_comparison(rows, "SOL", None)
    # Fresh venue wins despite worse raw numbers; stale never routes a live trade.
    assert comp["best_venue"] == "Hyperliquid"
    assert comp["venues"][-1]["stale"] is True


def test_list_asset_venues_shape():
    out = list_asset_venues(_universe(), "SOL")
    assert out["base_asset"] == "SOL"
    assert out["venue_count"] == 3
    assert all("execution_score" in v for v in out["venues"])


def test_execution_preview_notes_and_warnings():
    row = _row("hyperliquid:SOL-PERP", "Hyperliquid", "hyperliquid", "SOL-PERP", "SOL",
               funding_rate=0.0002, oi_change_pct=15.0)
    prev = build_execution_preview(row)
    assert prev["market_id"] == "hyperliquid:SOL-PERP"
    assert prev["execution_score"] is not None
    for key in ("estimated_slippage_note", "funding_note", "liquidity_note", "crowding_note"):
        assert isinstance(prev[key], str) and prev[key]
    # Positive funding + fast OI expansion should surface as honest warnings.
    assert "Funding is positive" in prev["warnings"]
    assert "OI is expanding quickly" in prev["warnings"]
    assert prev["trade_url"].startswith("https://app.hyperliquid.xyz")


def test_best_venues_map_one_entry_per_asset():
    out = best_venues_map(_universe())
    by_asset = {e["base_asset"]: e for e in out}
    # One entry per distinct base asset (SOL across 3 venues collapses to 1).
    assert set(by_asset) == {"SOL", "ETH"}
    # SOL's best is the cleanest-execution venue (Hyperliquid).
    assert by_asset["SOL"]["venue"] == "Hyperliquid"
    assert by_asset["SOL"]["venue_count"] == 3
    assert by_asset["SOL"]["trade_url"].startswith("https://app.hyperliquid.xyz")
    # Single-venue asset still gets an entry (its own venue).
    assert by_asset["ETH"]["venue_count"] == 1


def test_best_venues_map_respects_asset_class():
    rows = [
        _row("trade-xyz:SPCX", "trade.xyz", "trade-xyz", "SPCX", "SPCX", asset_class="pre_ipo"),
        _row("bybit:SOLUSDT", "Bybit", "bybit", "SOLUSDT", "SOL", asset_class="crypto"),
    ]
    crypto = {e["base_asset"] for e in best_venues_map(rows, "crypto")}
    preipo = {e["base_asset"] for e in best_venues_map(rows, "pre_ipo")}
    assert crypto == {"SOL"}
    assert preipo == {"SPCX"}


def test_best_venues_map_skips_stale_when_fresh_exists():
    rows = [
        _row("bybit:SOLUSDT", "Bybit", "bybit", "SOLUSDT", "SOL", stale=True,
             spread_bps=0.2, liquidity_score=99.0),  # best numbers but stale
        _row("hyperliquid:SOL-PERP", "Hyperliquid", "hyperliquid", "SOL-PERP", "SOL",
             spread_bps=3.0, liquidity_score=70.0),
    ]
    entry = best_venues_map(rows)[0]
    assert entry["venue"] == "Hyperliquid"  # fresh wins routing


def test_execution_preview_no_advice_language():
    row = _row("bybit:SOLUSDT", "Bybit", "bybit", "SOLUSDT", "SOL")
    prev = build_execution_preview(row)
    blob = " ".join(
        [prev["estimated_slippage_note"], prev["funding_note"], prev["liquidity_note"],
         prev["crowding_note"], *prev["warnings"]]
    ).lower()
    for banned in ("buy now", "sell now", "long now", "short now", "guaranteed", "profit", "signal"):
        assert banned not in blob
