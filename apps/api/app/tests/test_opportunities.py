"""Opportunity-feed ranking regression tests.

The feed ranks "what's moving now", so frozen data from a degraded source must
never out-rank live data — even if the stale row's last score was higher.
"""
from __future__ import annotations

from app.services.opportunities import build_opportunities, mover_labels


def _row(market_id: str, *, interest: float, quality: float, stale: bool, volume: float = 1e9) -> dict:
    return {
        "market_id": market_id,
        "symbol": market_id,
        "base_asset": market_id,
        "venue": "V",
        "venue_slug": "v",
        "asset_class": "crypto",
        "price": 100.0,
        "price_change_24h": 1.0,
        "volume_24h": volume,
        "open_interest_usd": 1e8,
        "oi_change_pct": 5.0,
        "funding_rate": 0.0001,
        "annualized_funding": 0.1,
        "spread_bps": 2.0,
        "quality_score": quality,
        "interest_score": interest,
        "risk_score": 80.0,
        "status_tags": ["Hot"],
        "stale": stale,
        "age_seconds": 600 if stale else 5,
    }


def test_fresh_outranks_stale_even_with_lower_score():
    # Stale row has the higher interest/opportunity score, but it's frozen.
    stale_hot = _row("STALE", interest=95, quality=90, stale=True)
    fresh_mid = _row("FRESH", interest=70, quality=80, stale=False)

    cards = build_opportunities([stale_hot, fresh_mid], bucket="hot", limit=10)
    order = [c["market_id"] for c in cards]

    assert order.index("FRESH") < order.index("STALE")
    assert cards[0]["market_id"] == "FRESH"


def test_stale_does_not_take_top_slot():
    fresh = [_row(f"F{i}", interest=50 + i, quality=70, stale=False) for i in range(5)]
    stale = _row("ZFROZEN", interest=99, quality=99, stale=True)

    cards = build_opportunities([stale, *fresh], bucket="hot", limit=10)

    # Every fresh row ranks ahead of the frozen one.
    frozen_rank = next(c["rank"] for c in cards if c["market_id"] == "ZFROZEN")
    fresh_ranks = [c["rank"] for c in cards if c["market_id"].startswith("F")]
    assert all(fr < frozen_rank for fr in fresh_ranks)


def test_stale_still_shown_when_nothing_is_fresh():
    # Broad outage: deprioritize, don't blank the feed.
    only_stale = [_row("A", interest=80, quality=80, stale=True)]
    cards = build_opportunities(only_stale, bucket="hot", limit=10)
    assert [c["market_id"] for c in cards] == ["A"]


def _mover(market_id: str, move: float, **over) -> dict:
    r = _row(market_id, interest=60, quality=70, stale=False)
    r["price_change_window"] = move
    r.update(over)
    return r


def test_movers_bucket_ranks_by_move_magnitude():
    rows = [
        _mover("BIG", -8.0),   # biggest absolute move (down)
        _mover("MID", 3.0),
        _mover("SMALL", 0.4),  # below the noise floor -> excluded
        _mover("FLAT", None),  # no windowed price -> excluded
    ]
    cards = build_opportunities(rows, bucket="movers", limit=10)
    ids = [c["market_id"] for c in cards]
    assert ids == ["BIG", "MID"]  # ranked by |move|, noise/None dropped
    assert cards[0]["price_change_window"] == -8.0


def test_movers_excludes_thin_illiquid():
    rows = [
        _mover("THIN", 12.0, status_tags=["Thin Liquidity"]),
        _mover("REAL", 2.0),
    ]
    ids = [c["market_id"] for c in build_opportunities(rows, bucket="movers", limit=10)]
    assert ids == ["REAL"]  # a big move on a thin book is not a tradeable mover


def test_adjusted_score_prefers_clean_breakout_over_bigger_chop():
    # CHOP has the larger raw move but is chronically volatile; CLEAN is a smaller
    # move on a calm, quality book — the volatility-adjusted score flips the order.
    chop = _mover("CHOP", 6.0, volatility_score=95)
    clean = _mover("CLEAN", 5.0, volatility_score=20, quality_score=80)
    cards = build_opportunities([chop, clean], bucket="movers", limit=10)
    ids = [c["market_id"] for c in cards]
    assert ids[0] == "CLEAN"   # adjusted score wins over raw magnitude
    assert "CHOP" in ids       # but high-vol markets are never hidden


def test_mover_labels_classify_and_confirm():
    clean = _mover("C", 5.0, volatility_score=20, quality_score=80,
                   oi_change_pct=6, status_tags=["Hot", "Strong Flow"])
    assert mover_labels(clean) == ["Clean Breakout", "Confirmed by OI", "Confirmed by Volume"]

    # Extreme vol on a junky book (low quality) -> chop.
    chop = _mover("H", 5.0, volatility_score=90, quality_score=45,
                  oi_change_pct=0, status_tags=["Hot"])
    assert mover_labels(chop)[0] == "High-Vol Chop"

    # Mediocre book, not extreme vol -> neither clean nor chop.
    mid = _mover("M", 5.0, volatility_score=60, quality_score=55,
                 oi_change_pct=0, status_tags=["Hot"])
    assert mover_labels(mid)[0] == "Volatility-Adjusted Move"

    quiet = _mover("Q", 0.3, volatility_score=20)  # below the move floor
    assert mover_labels(quiet) == []
