"""/markets route tests: exact asset filter (M7) and pagination (M3)."""
from __future__ import annotations

from app.api import routes_markets as R


def _row(symbol: str, base: str, *, quality: float = 70.0, rank_seed: float = 0.0) -> dict:
    return {
        "db_id": rank_seed,
        "market_id": f"v:{symbol}",
        "symbol": symbol,
        "venue": "V",
        "venue_slug": "v",
        "venue_type": "CEX",
        "base_asset": base,
        "quote_asset": "USDT",
        "asset_class": "crypto",
        "contract_type": "linear",
        "quality_score": quality,
        "interest_score": 50.0,
        "risk_score": 50.0,
        "price": 1.0,
        "price_change_24h": 0.0,
        "volume_24h": 1e6,
        "open_interest": 1.0,
        "open_interest_usd": 1e6,
        "oi_change_pct": None,
        "funding_rate": 0.0,
        "annualized_funding": 0.0,
        "spread_bps": 1.0,
        "basis_bps": 0.0,
        "age_seconds": 5.0,
        "stale": False,
        "status_tags": [],
        "reason": "",
    }


def test_asset_filter_is_exact_not_substring():
    rows = [_row("ETHUSDT", "ETH"), _row("ETHFIUSDT", "ETHFI"), _row("WETHUSDT", "WETH")]
    out = R._filtered_sorted(
        rows, venue=None, asset="ETH", min_quality=None, min_interest=None,
        market_type=None, hide_dead=False, sort_by="quality",
    )
    bases = {r["base_asset"] for r in out}
    assert bases == {"ETH"}  # ETHFI / WETH must NOT match "ETH"


def test_markets_pagination():
    rows = list(range(50))
    assert R._paginate(rows, 10, 0) == list(range(10))
    assert R._paginate(rows, 10, 10) == list(range(10, 20))


def test_markets_response_is_capped():
    rows = list(range(R._MARKETS_MAX_PAGE + 500))
    # No explicit limit -> capped at the ceiling, never unbounded.
    assert len(R._paginate(rows, None, 0)) == R._MARKETS_MAX_PAGE
    # An over-large explicit limit is also clamped.
    assert len(R._paginate(rows, 99999, 0)) == R._MARKETS_MAX_PAGE
