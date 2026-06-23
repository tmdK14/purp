"""Binance USD-M Futures connector (public endpoints, no auth required).

Endpoints used (https://fapi.binance.com):
  /fapi/v1/exchangeInfo        -> instrument list
  /fapi/v1/ticker/24hr         -> 24h volume / price change / last price
  /fapi/v1/premiumIndex        -> mark price, index price, funding rate
  /fapi/v1/openInterest        -> current open interest (per symbol)
  /fapi/v1/depth               -> order book (per symbol)

All calls degrade gracefully: any failure is recorded on the snapshot's
`errors` list and leaves the corresponding fields as None.
"""
from __future__ import annotations

import asyncio

import httpx

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


class BinanceAdapter(BasePerpAdapter):
    venue_slug = "binance"
    venue_name = "Binance Futures"
    venue_type = "CEX"
    base_url = "https://fapi.binance.com"
    # Quote assets to list. Subclasses for Binance-compatible venues (e.g. Aster)
    # can widen this to pick up USD/USDC-quoted perps too.
    quote_assets = {"USDT"}

    async def _get(self, path: str, params: dict | None = None):
        resp = await self.client.get(self.base_url + path, params=params)
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        info = await self._get("/fapi/v1/exchangeInfo")
        markets: list[NormalizedMarket] = []
        for s in info.get("symbols", []):
            if s.get("contractType") != "PERPETUAL":
                continue
            if s.get("status") != "TRADING":
                continue
            if s.get("quoteAsset") not in self.quote_assets:
                continue  # linear stable-quoted perps only
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=s["symbol"],
                    base_asset=s.get("baseAsset", ""),
                    quote_asset=s.get("quoteAsset", ""),
                    contract_type="linear",
                    margin_asset=s.get("marginAsset", ""),
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        # --- Bulk calls: price/volume/change + mark/index/funding for ALL pairs ---
        tickers: dict[str, dict] = {}
        premium: dict[str, dict] = {}
        try:
            for t in await self._get("/fapi/v1/ticker/24hr"):
                tickers[t["symbol"]] = t
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"ticker/24hr: {exc}") from exc
        try:
            for p in await self._get("/fapi/v1/premiumIndex"):
                premium[p["symbol"]] = p
        except Exception as exc:  # noqa: BLE001
            premium = {}

        # Build a base snapshot for every market from the bulk data.
        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            t = tickers.get(m.symbol, {})
            p = premium.get(m.symbol, {})
            snap.last_price = safe_float(t.get("lastPrice"))
            snap.volume_24h = safe_float(t.get("quoteVolume"))
            snap.price_change_24h = safe_float(t.get("priceChangePercent"))
            snap.mark_price = safe_float(p.get("markPrice"))
            snap.index_price = safe_float(p.get("indexPrice"))
            snap.funding_rate = safe_float(p.get("lastFundingRate"))
            snap.funding_interval_hours = 8.0
            snaps[m.symbol] = snap

        # --- Heavy per-symbol calls (open interest + order book) for top-N ---
        ranked = sorted(markets, key=lambda m: snaps[m.symbol].volume_24h or 0, reverse=True)
        heavy = [] if orderbook_top_n is None else (
            ranked if orderbook_top_n <= 0 else ranked[:orderbook_top_n]
        )
        sem = asyncio.Semaphore(10)

        async def enrich(m: NormalizedMarket) -> None:
            snap = snaps[m.symbol]
            async with sem:
                try:
                    oi = await self._get("/fapi/v1/openInterest", {"symbol": m.symbol})
                    snap.open_interest = safe_float(oi.get("openInterest"))
                    if snap.open_interest is not None and snap.mark_price is not None:
                        snap.open_interest_usd = snap.open_interest * snap.mark_price
                except Exception as exc:  # noqa: BLE001
                    snap.errors.append(f"oi: {exc}")
                try:
                    ob = await self._get("/fapi/v1/depth", {"symbol": m.symbol, "limit": 50})
                    bids = [(float(px), float(qty)) for px, qty in ob.get("bids", [])]
                    asks = [(float(px), float(qty)) for px, qty in ob.get("asks", [])]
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

        await asyncio.gather(*(enrich(m) for m in heavy))
        return list(snaps.values())
