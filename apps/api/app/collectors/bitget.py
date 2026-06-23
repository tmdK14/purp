"""Bitget connector — pre-IPO perps only.

Bitget is the #2 venue by pre-IPO volume. Its pre-IPO contracts (SPCX, OPENAI,
ANTHROPIC, ...) live in the ordinary USDT-margined perp list, distinguished only
by base coin — so we surface just the curated pre-IPO subset (see preipo.py),
not Bitget's whole crypto universe (other connectors already cover crypto).

Public REST v2 (no auth):
  GET /api/v2/mix/market/contracts?productType=usdt-futures  -> instruments
  GET /api/v2/mix/market/tickers?productType=usdt-futures     -> all tickers (bulk)
"""
from __future__ import annotations

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, safe_float
from .preipo import is_pre_ipo


class BitgetAdapter(BasePerpAdapter):
    venue_slug = "bitget"
    venue_name = "Bitget"
    venue_type = "CEX"
    base_url = "https://api.bitget.com"
    _PRODUCT = "usdt-futures"

    async def _get(self, path: str) -> dict:
        resp = await self.client.get(
            self.base_url + path, params={"productType": self._PRODUCT}
        )
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        data = await self._get("/api/v2/mix/market/contracts")
        markets: list[NormalizedMarket] = []
        for it in data.get("data", []):
            base = (it.get("baseCoin") or "").upper()
            if it.get("symbolType") != "perpetual" or not is_pre_ipo(base):
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=it.get("symbol", base),  # e.g. "SPCXUSDT"
                    base_asset=base,
                    quote_asset=it.get("quoteCoin", "USDT"),
                    contract_type="linear",
                    margin_asset="USDT",
                    asset_class="pre_ipo",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._get("/api/v2/mix/market/tickers")
        by_symbol = {t.get("symbol"): t for t in data.get("data", [])}

        snaps: list[NormalizedSnapshot] = []
        for m in markets:
            s = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            t = by_symbol.get(m.symbol)
            if t:
                s.mark_price = safe_float(t.get("markPrice")) or safe_float(t.get("lastPr"))
                s.last_price = safe_float(t.get("lastPr"))
                s.index_price = safe_float(t.get("indexPrice"))
                s.funding_rate = safe_float(t.get("fundingRate"))
                s.funding_interval_hours = 8.0  # Bitget USDT perps fund 8-hourly
                s.volume_24h = safe_float(t.get("usdtVolume"))
                s.open_interest = safe_float(t.get("holdingAmount"))
                ch = safe_float(t.get("change24h"))  # fraction, e.g. -0.0089
                if ch is not None:
                    s.price_change_24h = ch * 100
                s.best_bid = safe_float(t.get("bidPr"))
                s.best_ask = safe_float(t.get("askPr"))
                s.bid_size = safe_float(t.get("bidSz"))
                s.ask_size = safe_float(t.get("askSz"))
                if s.open_interest is not None and s.mark_price is not None:
                    s.open_interest_usd = s.open_interest * s.mark_price
            snaps.append(s)
        return snaps
