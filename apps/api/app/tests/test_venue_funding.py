"""Per-venue funding-unit normalization tests.

Funding conventions differ wildly per venue (per-interval fraction vs annualized
vs absolute-quote-per-contract vs which interval). Getting one wrong puts a
garbage APR at the top of the feed (funding feeds the interest score), so each
venue's convention is pinned here.
"""
from __future__ import annotations

import asyncio

import httpx

from app.collectors.base import NormalizedMarket
from app.collectors.bybit import BybitAdapter
from app.collectors.kraken_futures import KrakenFuturesAdapter
from app.collectors.lighter import LighterAdapter
from app.services import metrics as M


def _adapter(cls, routes: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        for frag, payload in routes.items():
            if frag in str(request.url):
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={})

    return cls(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_kraken_funding_is_relative_and_hourly():
    # Kraken fundingRate is ABSOLUTE (quote/contract): -0.01127 at mark 1801.7 is a
    # ~-5.5% APR, not the ~-1234% the raw value at 8h would imply.
    tickers = {
        "tickers": [
            {
                "tag": "perpetual",
                "pair": "ANTHROPICx:USD",
                "symbol": "PF_ANTHROPICXUSD",
                "markPrice": 1801.7,
                "last": 1801.0,
                "indexPrice": 1801.5,
                "fundingRate": -0.01127171192632131,
                "volumeQuote": 16165.3,
                "openInterest": 18.08,
                "change24h": 0.56,
            }
        ]
    }
    adapter = _adapter(KrakenFuturesAdapter, {"tickers": tickers})
    markets = [NormalizedMarket("kraken-futures", "PF_ANTHROPICXUSD", "ANTHROPIC", "USD",
                                asset_class="pre_ipo")]
    snap = asyncio.run(adapter.fetch_snapshots(markets))[0]

    assert snap.funding_interval_hours == 1.0
    apr = M.annualized_funding(snap.funding_rate, snap.funding_interval_hours)
    assert apr is not None and -0.10 < apr < 0.0  # ~-5.5% APR, sane and negative


def test_bybit_uses_reported_funding_interval():
    # Most Bybit pairs fund every 4h (240 min), not 8h — assuming 8h halves the
    # annualized funding for the majority of the board.
    instruments = {
        "retCode": 0,
        "result": {
            "list": [
                {"symbol": "FOURUSDT", "status": "Trading", "quoteCoin": "USDT",
                 "baseCoin": "FOUR", "settleCoin": "USDT", "fundingInterval": 240},
                {"symbol": "EIGHTUSDT", "status": "Trading", "quoteCoin": "USDT",
                 "baseCoin": "EIGHT", "settleCoin": "USDT", "fundingInterval": 480},
            ]
        },
    }
    tickers = {
        "retCode": 0,
        "result": {
            "list": [
                {"symbol": "FOURUSDT", "lastPrice": "10", "markPrice": "10",
                 "fundingRate": "0.0001", "turnover24h": "1e6", "openInterest": "100"},
                {"symbol": "EIGHTUSDT", "lastPrice": "10", "markPrice": "10",
                 "fundingRate": "0.0001", "turnover24h": "1e6", "openInterest": "100"},
            ]
        },
    }
    adapter = _adapter(
        BybitAdapter,
        {"instruments-info": instruments, "tickers": tickers},
    )
    markets = asyncio.run(adapter.fetch_markets())
    snaps = {s.symbol: s for s in asyncio.run(adapter.fetch_snapshots(markets, orderbook_top_n=None))}

    assert snaps["FOURUSDT"].funding_interval_hours == 4.0
    assert snaps["EIGHTUSDT"].funding_interval_hours == 8.0
    # Same raw rate, half the interval => double the annualized funding.
    four = M.annualized_funding(snaps["FOURUSDT"].funding_rate, 4.0)
    eight = M.annualized_funding(snaps["EIGHTUSDT"].funding_rate, 8.0)
    assert abs(four - 2 * eight) < 1e-9


def test_lighter_uses_its_own_funding_not_another_venue():
    details = {
        "order_book_details": [
            {
                "symbol": "BTC",
                "market_id": 1,
                "market_type": "perp",
                "status": "active",
                "last_trade_price": 62654.9,
                "daily_quote_token_volume": 6.07e8,
                "daily_price_change": 0.49,
                "open_interest": 1881.06,
            }
        ]
    }
    # Other venues' rows must be ignored; lighter's own (-4.8e-5) must win even
    # though binance's row comes last in the list.
    funding = {
        "funding_rates": [
            {"exchange": "lighter", "symbol": "BTC", "rate": -4.8e-5},
            {"exchange": "hyperliquid", "symbol": "BTC", "rate": -6.7e-6},
            {"exchange": "binance", "symbol": "BTC", "rate": 9.9e-4},
        ]
    }
    adapter = _adapter(
        LighterAdapter,
        {"orderBookDetails": details, "funding-rates": funding},
    )
    markets = [NormalizedMarket("lighter", "BTC", "BTC", "USDC")]
    snap = asyncio.run(adapter.fetch_snapshots(markets, orderbook_top_n=None))[0]

    assert snap.funding_rate == -4.8e-5  # lighter's own, not binance's 9.9e-4
