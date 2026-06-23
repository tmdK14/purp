"""trade.xyz connector — pre-IPO perps deployed on Hyperliquid via HIP-3.

trade.xyz is a builder-deployed perp dex on Hyperliquid (dex name "xyz"). It lists
tokenized public equities/commodities/FX *and* a handful of pre-IPO private-company
perps (SpaceX, etc.). We surface ONLY the pre-IPO subset (see preipo.py).

Hyperliquid's public `info` API namespaces builder markets as "<dex>:<COIN>" and is
queried with a `dex` field:
  {"type":"meta","dex":"xyz"}              -> universe for the builder dex
  {"type":"metaAndAssetCtxs","dex":"xyz"}  -> [meta, assetCtxs] for that dex
  {"type":"l2Book","coin":"xyz:SPCX"}      -> L2 book (coin carries the dex prefix)

We store the clean base ticker as `symbol` ("SPCX") and reconstruct the namespaced
HL coin name ("xyz:SPCX") for ctx/orderbook lookups.
"""
from __future__ import annotations

import asyncio

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float
from .preipo import is_pre_ipo

DEX = "xyz"


class TradeXyzAdapter(BasePerpAdapter):
    venue_slug = "trade-xyz"
    venue_name = "trade.xyz"
    venue_type = "DEX"
    base_url = "https://api.hyperliquid.xyz"

    def _coin(self, symbol: str) -> str:
        return f"{DEX}:{symbol}"

    async def _info(self, body: dict):
        resp = await self.client.post(self.base_url + "/info", json=body)
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        meta = await self._info({"type": "meta", "dex": DEX})
        markets: list[NormalizedMarket] = []
        for a in meta.get("universe", []):
            if a.get("isDelisted"):
                continue
            name = a.get("name", "")  # e.g. "xyz:SPCX"
            base = name.split(":", 1)[1] if ":" in name else name
            if not base or not is_pre_ipo(base):
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=base,
                    base_asset=base,
                    quote_asset="USD",
                    contract_type="linear",
                    margin_asset="USDC",
                    asset_class="pre_ipo",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._info({"type": "metaAndAssetCtxs", "dex": DEX})
        universe = data[0].get("universe", [])
        ctxs = data[1]
        ctx_by_name: dict[str, dict] = {}
        for a, c in zip(universe, ctxs):
            ctx_by_name[a.get("name")] = c

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            c = ctx_by_name.get(self._coin(m.symbol), {})
            snap.mark_price = safe_float(c.get("markPx"))
            snap.index_price = safe_float(c.get("oraclePx"))
            snap.last_price = safe_float(c.get("midPx")) or snap.mark_price
            snap.funding_rate = safe_float(c.get("funding"))
            snap.funding_interval_hours = 1.0  # Hyperliquid funds hourly
            snap.volume_24h = safe_float(c.get("dayNtlVlm"))
            snap.open_interest = safe_float(c.get("openInterest"))
            prev = safe_float(c.get("prevDayPx"))
            if snap.mark_price and prev:
                snap.price_change_24h = (snap.mark_price / prev - 1) * 100
            if snap.open_interest is not None and snap.mark_price is not None:
                snap.open_interest_usd = snap.open_interest * snap.mark_price
            snaps[m.symbol] = snap

        # Pre-IPO universe is tiny; fetch order books for all of them — unless this
        # is a fast ticker-only pass (orderbook_top_n is None).
        targets: list[NormalizedMarket] = [] if orderbook_top_n is None else markets
        sem = asyncio.Semaphore(8)

        async def enrich(m: NormalizedMarket) -> None:
            snap = snaps[m.symbol]
            async with sem:
                try:
                    ob = await self._info({"type": "l2Book", "coin": self._coin(m.symbol)})
                    levels = ob.get("levels", [])
                    bids = [(float(l["px"]), float(l["sz"])) for l in levels[0]] if len(levels) > 0 else []
                    asks = [(float(l["px"]), float(l["sz"])) for l in levels[1]] if len(levels) > 1 else []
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

        await asyncio.gather(*(enrich(m) for m in targets))
        return list(snaps.values())
