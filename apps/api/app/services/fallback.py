"""Clearly-labeled MOCK/FALLBACK data.

Only used when a live venue API fails or returns nothing, so the dashboard still
renders during local development. Every fallback snapshot is flagged so the UI /
logs can show that the data is not live.
"""
from __future__ import annotations

import random

from ..collectors.base import NormalizedMarket, NormalizedSnapshot

_FALLBACK_ASSETS = [
    ("BTCUSDT", "BTC", 64000, 1.5e9, 9.0e9),
    ("ETHUSDT", "ETH", 3200, 9.0e8, 4.0e9),
    ("SOLUSDT", "SOL", 145, 6.0e8, 1.2e9),
    ("XRPUSDT", "XRP", 0.52, 2.0e8, 5.0e8),
    ("DOGEUSDT", "DOGE", 0.13, 1.5e8, 3.0e8),
]


def fallback_markets(venue_slug: str) -> list[NormalizedMarket]:
    return [
        NormalizedMarket(venue_slug=venue_slug, symbol=sym, base_asset=base, quote_asset="USDT")
        for sym, base, *_ in _FALLBACK_ASSETS
    ]


def fallback_snapshots(venue_slug: str) -> list[NormalizedSnapshot]:
    rng = random.Random(hash(venue_slug) & 0xFFFF)
    snaps: list[NormalizedSnapshot] = []
    for sym, _base, price, vol, oi in _FALLBACK_ASSETS:
        spread = price * rng.uniform(0.00005, 0.0006)
        bid = price - spread / 2
        ask = price + spread / 2
        depth10 = oi * rng.uniform(0.001, 0.01)
        depth50 = depth10 * rng.uniform(3, 6)
        snaps.append(
            NormalizedSnapshot(
                venue_slug=venue_slug,
                symbol=sym,
                mark_price=price,
                last_price=price * rng.uniform(0.999, 1.001),
                index_price=price * rng.uniform(0.9995, 1.0005),
                funding_rate=rng.uniform(-0.0004, 0.0004),
                funding_interval_hours=8.0,
                open_interest=oi / price,
                open_interest_usd=oi,
                volume_24h=vol * rng.uniform(0.7, 1.4),
                price_change_24h=rng.uniform(-6, 6),
                best_bid=bid,
                best_ask=ask,
                bid_size=rng.uniform(1, 50),
                ask_size=rng.uniform(1, 50),
                depth_10bps_bid=depth10 * rng.uniform(0.4, 0.6),
                depth_10bps_ask=depth10 * rng.uniform(0.4, 0.6),
                depth_50bps_bid=depth50 * rng.uniform(0.4, 0.6),
                depth_50bps_ask=depth50 * rng.uniform(0.4, 0.6),
                errors=["FALLBACK_MOCK_DATA"],
            )
        )
    return snaps
