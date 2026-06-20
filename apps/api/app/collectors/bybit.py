"""Bybit V5 connector (public endpoints, category=linear).

Endpoints used (https://api.bybit.com):
  /v5/market/instruments-info?category=linear  -> instrument list
  /v5/market/tickers?category=linear           -> price, funding, OI, volume (bulk)
  /v5/market/orderbook?category=linear&symbol= -> order book (per symbol)

Bybit's bulk tickers endpoint already returns mark/index price, funding rate,
open interest and 24h volume, so we only need per-symbol calls for the book.
"""
from __future__ import annotations

import asyncio

import httpx

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


class BybitAdapter(BasePerpAdapter):
    venue_slug = "bybit"
    venue_name = "Bybit"
    venue_type = "CEX"
    base_url = "https://api.bybit.com"

    async def _get(self, path: str, params: dict | None = None):
        resp = await self.client.get(self.base_url + path, params=params)
        resp.raise_for_status()
        data = resp.json()
        if data.get("retCode") not in (0, None):
            raise RuntimeError(f"bybit retCode={data.get('retCode')} {data.get('retMsg')}")
        return data.get("result", {})

    async def fetch_markets(self) -> list[NormalizedMarket]:
        result = await self._get("/v5/market/instruments-info", {"category": "linear"})
        markets: list[NormalizedMarket] = []
        for s in result.get("list", []):
            if s.get("status") != "Trading":
                continue
            if s.get("quoteCoin") != "USDT":
                continue  # MVP: linear USDT perps only
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=s["symbol"],
                    base_asset=s.get("baseCoin", ""),
                    quote_asset=s.get("quoteCoin", ""),
                    contract_type="linear",
                    margin_asset=s.get("settleCoin", ""),
                )
            )
        return markets

    async def fetch_snapshots(self, markets: list[NormalizedMarket]) -> list[NormalizedSnapshot]:
        symbols = {m.symbol for m in markets}
        tickers: dict[str, dict] = {}
        try:
            result = await self._get("/v5/market/tickers", {"category": "linear"})
            for t in result.get("list", []):
                tickers[t["symbol"]] = t
        except Exception as exc:  # noqa: BLE001
            tickers = {"__error__": {"err": str(exc)}}

        async def build(m: NormalizedMarket) -> NormalizedSnapshot:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            t = tickers.get(m.symbol, {})
            snap.last_price = safe_float(t.get("lastPrice"))
            snap.mark_price = safe_float(t.get("markPrice"))
            snap.index_price = safe_float(t.get("indexPrice"))
            snap.funding_rate = safe_float(t.get("fundingRate"))
            snap.funding_interval_hours = 8.0
            snap.volume_24h = safe_float(t.get("turnover24h"))
            snap.price_change_24h = (
                safe_float(t.get("price24hPcnt"), 0.0) * 100
                if t.get("price24hPcnt") is not None
                else None
            )
            snap.open_interest = safe_float(t.get("openInterest"))
            oi_usd = safe_float(t.get("openInterestValue"))
            if oi_usd is not None:
                snap.open_interest_usd = oi_usd
            elif snap.open_interest is not None and snap.mark_price is not None:
                snap.open_interest_usd = snap.open_interest * snap.mark_price

            try:
                ob = await self._get(
                    "/v5/market/orderbook", {"category": "linear", "symbol": m.symbol, "limit": 50}
                )
                bids = [(float(px), float(qty)) for px, qty in ob.get("b", [])]
                asks = [(float(px), float(qty)) for px, qty in ob.get("a", [])]
                if bids and asks:
                    snap.best_bid, snap.bid_size = bids[0]
                    snap.best_ask, snap.ask_size = asks[0]
                    mid = (snap.best_bid + snap.best_ask) / 2
                    snap.depth_10bps_bid = compute_depth(bids, mid, 10)
                    snap.depth_10bps_ask = compute_depth(asks, mid, 10)
                    snap.depth_50bps_bid = compute_depth(bids, mid, 50)
                    snap.depth_50bps_ask = compute_depth(asks, mid, 50)
            except Exception as exc:  # noqa: BLE001
                snap.errors.append(f"depth: {exc}")

            return snap

        sem = asyncio.Semaphore(8)

        async def guarded(m: NormalizedMarket) -> NormalizedSnapshot:
            async with sem:
                try:
                    return await build(m)
                except Exception as exc:  # noqa: BLE001
                    s = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
                    s.errors.append(str(exc))
                    return s

        return await asyncio.gather(*(guarded(m) for m in markets if m.symbol in symbols))
