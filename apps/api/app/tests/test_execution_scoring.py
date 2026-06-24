"""Execution Score formula + penalties."""
from __future__ import annotations

from app.services.execution_scoring import (
    execution_confidence,
    funding_sanity,
    reliability,
    score_options,
    total_depth,
)


def _row(market_id, venue_slug, **over):
    base = {
        "market_id": market_id,
        "venue": venue_slug.title(),
        "venue_slug": venue_slug,
        "symbol": "SOLUSDT",
        "base_asset": "SOL",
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
        "price": 100.0,
        "stale": False,
        "status_tags": [],
    }
    base.update(over)
    return base


def test_funding_sanity_monotonic():
    assert funding_sanity(0.0) == 100
    assert funding_sanity(0.1) > funding_sanity(0.5) > funding_sanity(1.0)
    assert funding_sanity(None) is None


def test_total_depth_and_reliability():
    assert total_depth(_row("a", "v")) == 1e6
    assert total_depth({"depth_10bps_bid": None, "depth_10bps_ask": None}) is None
    assert reliability(_row("a", "v")) == 100.0
    assert reliability({"price": 1.0}) == 20.0  # 1 of 5 core fields


def test_tighter_spread_and_deeper_book_score_higher():
    tight = _row("hl:SOL", "hyperliquid", spread_bps=1.0, depth_10bps_bid=2e6, depth_10bps_ask=2e6)
    wide = _row("ok:SOL", "okx", spread_bps=20.0, depth_10bps_bid=1e4, depth_10bps_ask=1e4)
    scored = {r["market_id"]: r for r in score_options([tight, wide])}
    assert scored["hl:SOL"]["execution_score"] > scored["ok:SOL"]["execution_score"]


def test_stale_is_heavily_penalized():
    fresh = _row("a", "bybit")
    stale = _row("b", "bybit", stale=True)
    scored = {r["market_id"]: r for r in score_options([fresh, stale])}
    # Same inputs except stale flag -> stale must be far lower (≈0.4x).
    assert scored["b"]["execution_score"] < scored["a"]["execution_score"]
    assert scored["b"]["execution_score"] <= scored["a"]["execution_score"] * 0.5 + 0.1


def test_extreme_funding_penalized():
    calm = _row("a", "bybit", annualized_funding=0.05)
    extreme = _row("b", "bybit", annualized_funding=1.2)
    scored = {r["market_id"]: r for r in score_options([calm, extreme])}
    assert scored["a"]["execution_score"] > scored["b"]["execution_score"]


def test_missing_orderbook_penalized_but_not_fatal():
    full = _row("a", "bybit")
    nobook = _row(
        "b", "bybit", spread_bps=None, depth_10bps_bid=None, depth_10bps_ask=None
    )
    scored = {r["market_id"]: r for r in score_options([full, nobook])}
    # Still produces a score (from liquidity/quality/funding/reliability)...
    assert scored["b"]["execution_score"] is not None
    # ...but lower than the venue that has a book.
    assert scored["b"]["execution_score"] < scored["a"]["execution_score"]


def test_no_data_scores_low_via_reliability_not_none():
    # Reliability is always computable (fraction of core fields present), so a
    # data-less market is scored LOW (honest) rather than silently unranked.
    bare = {"market_id": "x", "venue_slug": "v", "symbol": "S", "stale": False}
    scored = score_options([bare])
    assert scored[0]["execution_score"] == 0.0


def test_confidence_high_for_complete_fresh_multi_venue():
    low, note = execution_confidence(_row("a", "bybit"), venue_count=3)
    assert low is False
    assert note == ""


def test_confidence_low_when_stale():
    low, note = execution_confidence(_row("a", "bybit", stale=True), venue_count=3)
    assert low is True
    assert "data delayed" in note and note.startswith("Verify before routing")


def test_confidence_low_for_single_venue():
    low, note = execution_confidence(_row("a", "bybit"), venue_count=1)
    assert low is True
    assert "single venue" in note


def test_confidence_low_when_no_book_or_incomplete():
    nobook = _row("a", "bybit", spread_bps=None, depth_10bps_bid=None, depth_10bps_ask=None,
                  funding_rate=None, open_interest_usd=None)
    low, note = execution_confidence(nobook, venue_count=3)
    assert low is True
    assert "no order book" in note and "incomplete data" in note


def test_input_rows_not_mutated():
    r = _row("a", "bybit")
    score_options([r])
    assert "execution_score" not in r  # returns copies, never mutates the cache
