"""Drift Protocol connector (public data API).

Endpoints (https://data.api.drift.trade):
  /contracts                       -> per-market funding, open interest, price, vol
Order book (best-effort, separate host):
  https://dlob.drift.trade/l2?marketName=<ticker>&depth=20

NOTE: Drift's data API is fronted by a WAF that rejects many datacenter IPs (the
same blocking we see on Binance/Bybit), so this adapter is verified only through
the residential proxy in production. /contracts follows the common derivatives
"contracts" aggregator schema (ticker_id, base_currency, last_price, index_price,
quote_volume, open_interest, funding_rate); every field is read defensively so a
schema mismatch degrades gracefully rather than aborting the collection.
"""
from __future__ import annotations

import asyncio

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


class DriftAdapter(BasePerpAdapter):
    venue_slug = "drift"
    venue_name = "Drift"
    venue_type = "DEX"
    base_url = "https://data.api.drift.trade"
    dlob_url = "https://dlob.drift.trade"

    async def _get(self, url: str, params: dict | None = None):
        resp = await self.client.get(url, params=params)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _contracts(payload) -> list[dict]:
        if isinstance(payload, dict):
            return payload.get("contracts") or payload.get("data") or []
        return payload or []

    @staticmethod
    def _ticker(c: dict) -> str:
        return c.get("ticker_id") or c.get("ticker") or c.get("marketName") or ""

    async def fetch_markets(self) -> list[NormalizedMarket]:
        data = await self._get(self.base_url + "/contracts")
        markets: list[NormalizedMarket] = []
        for c in self._contracts(data):
            ptype = c.get("product_type") or c.get("contract_type")
            if ptype and str(ptype).upper() not in ("PERP", "PERPETUAL"):
                continue
            ticker = self._ticker(c)
            if not ticker:
                continue
            base = c.get("base_currency") or ticker.split("-")[0]
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=ticker,
                    base_asset=base,
                    quote_asset="USD",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._get(self.base_url + "/contracts")
        by_ticker = {self._ticker(c): c for c in self._contracts(data)}

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            c = by_ticker.get(m.symbol, {})
            snap.index_price = safe_float(c.get("index_price"))
            snap.mark_price = safe_float(c.get("last_price")) or snap.index_price
            snap.last_price = safe_float(c.get("last_price")) or snap.mark_price
            snap.volume_24h = safe_float(c.get("quote_volume")) or safe_float(c.get("volume24H"))
            snap.funding_rate = safe_float(c.get("funding_rate"))
            snap.funding_interval_hours = 1.0  # Drift funds hourly
            snap.open_interest = safe_float(c.get("open_interest")) or safe_float(c.get("oi"))
            if snap.open_interest is not None and snap.mark_price is not None:
                snap.open_interest_usd = snap.open_interest * snap.mark_price
            snaps[m.symbol] = snap

        ranked = sorted(markets, key=lambda m: snaps[m.symbol].volume_24h or 0, reverse=True)
        heavy = [] if orderbook_top_n is None else (
            ranked if orderbook_top_n <= 0 else ranked[:orderbook_top_n]
        )
        sem = asyncio.Semaphore(8)

        async def enrich(m: NormalizedMarket) -> None:
            snap = snaps[m.symbol]
            async with sem:
                try:
                    ob = await self._get(
                        self.dlob_url + "/l2", {"marketName": m.symbol, "depth": 20}
                    )
                    bids = [(float(b["price"]), float(b["size"])) for b in ob.get("bids", [])]
                    asks = [(float(a["price"]), float(a["size"])) for a in ob.get("asks", [])]
                    if bids and asks:
                        bids.sort(key=lambda x: -x[0])
                        asks.sort(key=lambda x: x[0])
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
