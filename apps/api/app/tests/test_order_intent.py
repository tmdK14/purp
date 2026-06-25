"""Order-intent preview: sizing, slippage-from-depth, funding, liquidation."""
from __future__ import annotations

import pytest

from app.services.order_intent import (
    build_order_preview,
    estimate_funding_cost,
    estimate_liquidation,
    estimate_slippage,
)


def _row(**over):
    base = {
        "market_id": "hyperliquid:SOL-PERP",
        "venue": "Hyperliquid",
        "venue_slug": "hyperliquid",
        "symbol": "SOL-PERP",
        "base_asset": "SOL",
        "quality_score": 80.0,
        "interest_score": 70.0,
        "risk_score": 50.0,
        "liquidity_score": 85.0,
        "spread_bps": 2.0,
        "depth_10bps_bid": 1e6,
        "depth_10bps_ask": 1e6,
        "depth_50bps_bid": 5e6,
        "depth_50bps_ask": 5e6,
        "funding_rate": 0.0001,
        "annualized_funding": 0.10,  # +10% APR
        "open_interest_usd": 1e8,
        "volume_24h": 1e9,
        "price": 100.0,
        "stale": False,
        "status_tags": [],
    }
    base.update(over)
    return base


# --- sizing ---------------------------------------------------------------
def test_size_usd_converts_to_base_and_margin():
    p = build_order_preview(_row(), "long", size_usd=10_000, leverage=5)
    assert p["notional_usd"] == 10_000
    assert p["base_size"] == 100.0  # $10k / $100
    assert p["margin_required_usd"] == 2_000  # notional / leverage


def test_size_base_converts_to_notional():
    p = build_order_preview(_row(), "short", size_base=50)
    assert p["notional_usd"] == 5_000  # 50 * $100
    assert p["base_size"] == 50.0


def test_invalid_inputs_raise():
    with pytest.raises(ValueError):
        build_order_preview(_row(), "sideways", size_usd=1000)
    with pytest.raises(ValueError):
        build_order_preview(_row(), "long")  # no size
    with pytest.raises(ValueError):
        build_order_preview(_row(), "long", size_usd=1000, size_base=10)  # both
    with pytest.raises(ValueError):
        build_order_preview(_row(), "long", size_usd=1000, leverage=0.5)


# --- slippage -------------------------------------------------------------
def test_slippage_within_inner_band():
    # Half of the 10bps ask depth ($1M) -> ~5 bps marginal level.
    s = estimate_slippage(_row(), "long", 500_000)
    assert s["slippage_bps"] == pytest.approx(5.0, abs=0.5)
    assert s["beyond_book"] is False


def test_slippage_beyond_visible_book_is_flagged():
    s = estimate_slippage(_row(), "long", 10_000_000)  # > $5M depth to 50bps
    assert s["beyond_book"] is True
    assert s["slippage_bps"] == 50.0  # lower bound at the deepest known level


def test_slippage_unknown_book_falls_back_to_half_spread():
    row = _row(depth_10bps_bid=None, depth_10bps_ask=None,
               depth_50bps_bid=None, depth_50bps_ask=None)
    s = estimate_slippage(row, "long", 10_000)
    assert s["slippage_bps"] == 1.0  # half of 2bps spread, floor only
    assert s["beyond_book"] is True


def test_slippage_unknown_book_and_spread_is_none():
    row = _row(depth_10bps_ask=None, depth_50bps_ask=None, spread_bps=None)
    s = estimate_slippage(row, "long", 10_000)
    assert s["slippage_bps"] is None


def test_long_and_short_use_opposite_book_sides():
    row = _row(depth_10bps_ask=1e6, depth_50bps_ask=5e6,
               depth_10bps_bid=2e4, depth_50bps_bid=4e4)  # thin bid side
    long_s = estimate_slippage(row, "long", 100_000)   # deep ask -> fine
    short_s = estimate_slippage(row, "short", 100_000)  # thin bid -> beyond book
    assert long_s["beyond_book"] is False
    assert short_s["beyond_book"] is True


# --- funding --------------------------------------------------------------
def test_long_pays_positive_funding_short_receives():
    long_f = estimate_funding_cost(_row(), "long", 100_000, 24)
    short_f = estimate_funding_cost(_row(), "short", 100_000, 24)
    # +10% APR over 24h on $100k: 100000 * 0.10 * 24/8760 ~= $27.4
    assert long_f["cost_usd"] == pytest.approx(27.4, abs=0.5)
    assert short_f["cost_usd"] == pytest.approx(-27.4, abs=0.5)


def test_funding_unknown_is_none():
    f = estimate_funding_cost(_row(annualized_funding=None), "long", 100_000, 8)
    assert f["cost_usd"] is None


# --- liquidation ----------------------------------------------------------
def test_liquidation_distance_and_price():
    long_l = estimate_liquidation(100.0, "long", 10)
    assert long_l["distance_pct"] == 10.0
    assert long_l["liquidation_price"] == pytest.approx(90.0)
    short_l = estimate_liquidation(100.0, "short", 10)
    assert short_l["liquidation_price"] == pytest.approx(110.0)


def test_no_leverage_has_no_liquidation():
    assert estimate_liquidation(100.0, "long", 1)["liquidation_price"] is None


# --- assembled preview ----------------------------------------------------
def test_preview_entry_price_includes_slippage_direction():
    long_p = build_order_preview(_row(), "long", size_usd=500_000)
    short_p = build_order_preview(_row(), "short", size_usd=500_000)
    assert long_p["estimated_entry_price"] > 100.0   # pays up
    assert short_p["estimated_entry_price"] < 100.0  # sells down


def test_preview_oi_context_and_warnings():
    # $5M order vs $100M OI = 5% -> large-vs-OI warning; positive funding warning.
    p = build_order_preview(_row(), "long", size_usd=5_000_000, leverage=20)
    assert p["open_interest_context"]["notional_vs_oi_pct"] == pytest.approx(5.0)
    assert any("open interest" in w.lower() for w in p["warnings"])
    assert any("funding" in w.lower() for w in p["warnings"])
    assert any("leverage" in w.lower() for w in p["warnings"])


def test_preview_beyond_book_lowers_confidence():
    p = build_order_preview(_row(), "long", size_usd=20_000_000)
    assert p["low_confidence"] is True
    assert p["slippage"]["beyond_book"] is True


def test_preview_no_advice_language():
    p = build_order_preview(_row(), "long", size_usd=10_000, leverage=10)
    blob = " ".join(
        [
            p["disclaimer"],
            p["confidence_note"],
            p["slippage"]["basis"],
            p["funding"]["basis"],
            p["liquidation"]["basis"],
            p["open_interest_context"]["basis"],
            *p["warnings"],
        ]
    ).lower()
    for banned in ("buy now", "sell now", "long now", "short now", "guaranteed", "profit", "signal"):
        assert banned not in blob
