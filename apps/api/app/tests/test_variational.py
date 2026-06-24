"""Variational connector normalization tests.

Variational's /metadata/stats reports funding_rate already ANNUALIZED. The rest
of the system stores a per-interval rate and annualizes downstream, so the
adapter must convert — otherwise the rate is annualized twice (~1095x) and a
real -44% APR shows as -50,000% APR at the top of the feed.
"""
from __future__ import annotations

import asyncio

import httpx

from app.collectors.base import NormalizedMarket
from app.collectors.variational import VariationalAdapter
from app.services import metrics as M

_STATS = {
    "listings": [
        {
            "ticker": "EWY",
            "mark_price": "198.69",
            "volume_24h": "1070000",
            "funding_rate": "-0.442820",  # annualized fraction => -44.28% APR
            "funding_interval_s": 28800,  # 8h
            "open_interest": {"long_open_interest": "400000", "short_open_interest": "347000"},
            "quotes": {"base": {"bid": "198.6", "ask": "198.8"}},
        },
        {
            "ticker": "BTC",
            "mark_price": "62740.44",
            "volume_24h": "5000000",
            "funding_rate": "0.023740",  # => 2.37% APR
            "funding_interval_s": 28800,
            "open_interest": {"long_open_interest": "1000000", "short_open_interest": "900000"},
            "quotes": {"base": {"bid": "62730", "ask": "62750"}},
        },
    ]
}


def _adapter_with_stats(stats: dict) -> VariationalAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=stats)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return VariationalAdapter(client)


def test_funding_is_not_double_annualized():
    adapter = _adapter_with_stats(_STATS)
    markets = [
        NormalizedMarket("variational", "EWY", "EWY", "USDC"),
        NormalizedMarket("variational", "BTC", "BTC", "USDC"),
    ]
    snaps = {s.symbol: s for s in asyncio.run(adapter.fetch_snapshots(markets))}

    # Re-annualizing the stored per-interval rate must reproduce the venue's
    # annual rate (within rounding), NOT ~1095x it.
    ewy = M.annualized_funding(snaps["EWY"].funding_rate, snaps["EWY"].funding_interval_hours)
    btc = M.annualized_funding(snaps["BTC"].funding_rate, snaps["BTC"].funding_interval_hours)
    assert ewy is not None and abs(ewy - (-0.442820)) < 1e-6
    assert btc is not None and abs(btc - 0.023740) < 1e-6
    # And both are sane APRs, not garbage.
    assert abs(ewy) < 1.0 and abs(btc) < 1.0
