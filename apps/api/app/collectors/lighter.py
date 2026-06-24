"""Lighter (zkLighter) connector (public API).

Endpoints used (https://mainnet.zklighter.elliot.ai):
  /api/v1/orderBookDetails                 -> all markets + last price / OI / 24h vol
  /api/v1/funding-rates                    -> current funding rate per market
  /api/v1/orderBookOrders?market_id=&limit -> L2 order book (per market)

orderBookDetails carries last_trade_price, open_interest (base units),
daily_quote_token_volume and daily_price_change (already a %). Funding comes from
the separate funding-rates endpoint, keyed by symbol. There is no separate mark
price, so last_trade_price is used as the mark.
"""
from __future__ import annotations

import asyncio

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


class LighterAdapter(BasePerpAdapter):
    venue_slug = "lighter"
    venue_name = "Lighter"
    venue_type = "DEX"
    base_url = "https://mainnet.zklighter.elliot.ai"

    async def _get(self, path: str, params: dict | None = None):
        resp = await self.client.get(self.base_url + path, params=params)
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        data = await self._get("/api/v1/orderBookDetails")
        markets: list[NormalizedMarket] = []
        for d in data.get("order_book_details", []):
            if d.get("market_type") != "perp" or d.get("status") != "active":
                continue
            sym = d.get("symbol", "")
            if not sym:
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=sym,
                    base_asset=sym,
                    quote_asset="USDC",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        details = (await self._get("/api/v1/orderBookDetails")).get("order_book_details", [])
        by_sym = {d.get("symbol"): d for d in details}
        mid_by_sym = {d.get("symbol"): d.get("market_id") for d in details}

        # The funding-rates endpoint is a CROSS-VENUE comparison: it returns a row
        # per (symbol, exchange) for binance/bybit/hyperliquid/lighter. We must keep
        # only Lighter's own rate — taking whatever row comes last would silently
        # show another venue's funding as Lighter's.
        funding: dict[str, float | None] = {}
        try:
            for fr in (await self._get("/api/v1/funding-rates")).get("funding_rates", []):
                if (fr.get("exchange") or "lighter") != "lighter":
                    continue
                funding[fr.get("symbol")] = safe_float(fr.get("rate"))
        except Exception:  # noqa: BLE001
            funding = {}

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            d = by_sym.get(m.symbol, {})
            snap.last_price = safe_float(d.get("last_trade_price"))
            snap.mark_price = snap.last_price
            snap.volume_24h = safe_float(d.get("daily_quote_token_volume"))
            snap.price_change_24h = safe_float(d.get("daily_price_change"))
            snap.open_interest = safe_float(d.get("open_interest"))
            snap.funding_rate = funding.get(m.symbol)
            snap.funding_interval_hours = 8.0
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
            market_id = mid_by_sym.get(m.symbol)
            if market_id is None:
                return
            async with sem:
                try:
                    ob = await self._get(
                        "/api/v1/orderBookOrders", {"market_id": market_id, "limit": 50}
                    )
                    bids = [
                        (float(b["price"]), float(b["remaining_base_amount"]))
                        for b in ob.get("bids", [])
                    ]
                    asks = [
                        (float(a["price"]), float(a["remaining_base_amount"]))
                        for a in ob.get("asks", [])
                    ]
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
