"""Hyperliquid connector (public `info` API, POST-based).

Endpoints used (https://api.hyperliquid.xyz/info, POST JSON):
  {"type":"metaAndAssetCtxs"}        -> [meta, assetCtxs] for ALL perps in one call
  {"type":"l2Book","coin":<name>}    -> L2 order book (per coin)

`metaAndAssetCtxs` returns two parallel arrays: meta.universe[i] describes coin i
and assetCtxs[i] holds its live stats (markPx, oraclePx, funding, openInterest in
base units, dayNtlVlm = 24h notional volume, prevDayPx). Hyperliquid funds hourly.
"""
from __future__ import annotations

import asyncio

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


class HyperliquidAdapter(BasePerpAdapter):
    venue_slug = "hyperliquid"
    venue_name = "Hyperliquid"
    venue_type = "DEX"
    base_url = "https://api.hyperliquid.xyz"

    async def _info(self, body: dict):
        resp = await self.client.post(self.base_url + "/info", json=body)
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        meta = await self._info({"type": "meta"})
        markets: list[NormalizedMarket] = []
        for a in meta.get("universe", []):
            if a.get("isDelisted"):
                continue
            name = a.get("name", "")
            if not name:
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=name,
                    base_asset=name,
                    quote_asset="USD",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_wallet_state(self, address: str) -> dict:
        """Return normalized public clearinghouse state for one wallet."""
        raw = await self._info({"type": "clearinghouseState", "user": address})
        summary = raw.get("marginSummary") or {}
        positions = []
        for wrapped in raw.get("assetPositions") or []:
            pos = wrapped.get("position") or {}
            size = safe_float(pos.get("szi"), 0.0) or 0.0
            if size == 0:
                continue
            mark = safe_float(pos.get("positionValue"))
            positions.append({
                "coin": pos.get("coin", ""),
                "signed_size": size,
                "notional_usd": abs(mark or 0.0),
                "entry_price": safe_float(pos.get("entryPx")),
                "leverage": safe_float((pos.get("leverage") or {}).get("value")),
                "liquidation_price": safe_float(pos.get("liquidationPx")),
                "unrealized_pnl_usd": safe_float(pos.get("unrealizedPnl")),
            })
        return {
            "address": address.lower(),
            "account_value_usd": safe_float(summary.get("accountValue"), 0.0) or 0.0,
            "total_notional_usd": safe_float(summary.get("totalNtlPos"), 0.0) or 0.0,
            "margin_used_usd": safe_float(summary.get("totalMarginUsed")),
            "withdrawable_usd": safe_float(raw.get("withdrawable")),
            "positions": positions,
        }

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._info({"type": "metaAndAssetCtxs"})
        universe = data[0].get("universe", [])
        ctxs = data[1]
        ctx_by_name: dict[str, dict] = {}
        for a, c in zip(universe, ctxs):
            ctx_by_name[a.get("name")] = c

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            c = ctx_by_name.get(m.symbol, {})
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

        ranked = sorted(markets, key=lambda m: snaps[m.symbol].volume_24h or 0, reverse=True)
        heavy = [] if orderbook_top_n is None else (
            ranked if orderbook_top_n <= 0 else ranked[:orderbook_top_n]
        )
        sem = asyncio.Semaphore(8)

        async def enrich(m: NormalizedMarket) -> None:
            snap = snaps[m.symbol]
            async with sem:
                try:
                    ob = await self._info({"type": "l2Book", "coin": m.symbol})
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

        await asyncio.gather(*(enrich(m) for m in heavy))
        return list(snaps.values())
