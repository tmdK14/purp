"""Coinbase International Exchange connector — pre-IPO valuation perps.

Coinbase International lists USDC-settled pre-IPO perps (SpaceX, OpenAI, Anthropic)
on its standard perp infrastructure. The price references a valuation index
(company equity valuation / 1e9), but the API shape is an ordinary perp, so it maps
straight onto NormalizedSnapshot. We surface only the curated pre-IPO subset.

Public REST (no auth):
  GET /api/v1/instruments                       -> all instruments (OI, 24h notional)
  GET /api/v1/instruments/{symbol}/quote        -> mark/index price, predicted funding,
                                                   best bid/ask
"""
from __future__ import annotations

import asyncio

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, safe_float
from .preipo import is_pre_ipo


class CoinbaseIntlAdapter(BasePerpAdapter):
    venue_slug = "coinbase-intl"
    venue_name = "Coinbase Intl"
    venue_type = "CEX"
    base_url = "https://api.international.coinbase.com"

    async def _get(self, path: str):
        resp = await self.client.get(self.base_url + path)
        resp.raise_for_status()
        return resp.json()

    async def _instruments(self) -> list[dict]:
        data = await self._get("/api/v1/instruments")
        return data if isinstance(data, list) else []

    async def fetch_markets(self) -> list[NormalizedMarket]:
        markets: list[NormalizedMarket] = []
        for it in await self._instruments():
            if it.get("type") != "PERP":
                continue
            base = (it.get("base_asset_name") or "").upper()
            if not is_pre_ipo(base):
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=it.get("symbol", base),  # e.g. "SPCX-PERP"
                    base_asset=base,
                    quote_asset=it.get("quote_asset_name", "USDC"),
                    contract_type="linear",
                    margin_asset="USDC",
                    asset_class="pre_ipo",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        # One bulk call covers OI + 24h notional for every instrument.
        inst_by_symbol: dict[str, dict] = {
            it.get("symbol"): it for it in await self._instruments()
        }

        snaps: dict[str, NormalizedSnapshot] = {}
        sem = asyncio.Semaphore(8)

        async def build(m: NormalizedMarket) -> None:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            inst = inst_by_symbol.get(m.symbol, {})
            snap.volume_24h = safe_float(inst.get("notional_24hr"))
            snap.open_interest = safe_float(inst.get("open_interest"))
            snap.funding_interval_hours = 1.0  # Coinbase Intl funds hourly
            async with sem:
                try:
                    q = await self._get(f"/api/v1/instruments/{m.symbol}/quote")
                    snap.mark_price = safe_float(q.get("mark_price"))
                    snap.index_price = safe_float(q.get("index_price"))
                    snap.last_price = safe_float(q.get("trade_price")) or snap.mark_price
                    pf = safe_float(q.get("predicted_funding"))
                    snap.funding_rate = pf
                    snap.predicted_funding_rate = pf
                    snap.best_bid = safe_float(q.get("best_bid_price"))
                    snap.best_ask = safe_float(q.get("best_ask_price"))
                    snap.bid_size = safe_float(q.get("best_bid_size"))
                    snap.ask_size = safe_float(q.get("best_ask_size"))
                except Exception as exc:  # noqa: BLE001
                    snap.errors.append(f"quote: {exc}")
            if snap.open_interest is not None and snap.mark_price is not None:
                snap.open_interest_usd = snap.open_interest * snap.mark_price
            snaps[m.symbol] = snap

        await asyncio.gather(*(build(m) for m in markets))
        return list(snaps.values())
