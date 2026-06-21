"""Aster DEX connector.

Aster exposes a Binance USD-M-compatible REST API (https://fapi.asterdex.com):
the exchangeInfo / ticker / premiumIndex / openInterest / depth endpoints are
identical in shape to Binance Futures, so we reuse the Binance adapter wholesale
and only widen the quote-asset filter (Aster lists USDT, USD and USDC perps).
"""
from __future__ import annotations

from .binance import BinanceAdapter


class AsterAdapter(BinanceAdapter):
    venue_slug = "aster"
    venue_name = "Aster"
    venue_type = "DEX"
    base_url = "https://fapi.asterdex.com"
    quote_assets = {"USDT", "USD", "USDC"}
