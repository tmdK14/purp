"""dYdX v4 connector (public indexer API).

Endpoints used (https://indexer.dydx.trade):
  /v4/perpetualMarkets                          -> all markets + live stats (bulk)
  /v4/orderbooks/perpetualMarket/{ticker}       -> L2 order book (per market)

perpetualMarkets returns a {markets: {TICKER: {...}}} map where each market has
oraclePrice, volume24H (quote), nextFundingRate (hourly), openInterest (base),
priceChange24H (absolute price move) and trades24H.
"""
from __future__ import annotations

import asyncio

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


class DydxAdapter(BasePerpAdapter):
    venue_slug = "dydx"
    venue_name = "dYdX"
    venue_type = "DEX"
    base_url = "https://indexer.dydx.trade"

    async def _get(self, path: str, params: dict | None = None):
        resp = await self.client.get(self.base_url + path, params=params)
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        data = await self._get("/v4/perpetualMarkets")
        markets: list[NormalizedMarket] = []
        for ticker, m in data.get("markets", {}).items():
            if m.get("status") != "ACTIVE":
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=ticker,
                    base_asset=ticker.split("-")[0],
                    quote_asset="USD",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._get("/v4/perpetualMarkets")
        mkts = data.get("markets", {})

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            d = mkts.get(m.symbol, {})
            snap.mark_price = safe_float(d.get("oraclePrice"))
            # dYdX's indexer exposes only the oracle price — there is no independent
            # mark vs index here. Setting index = mark fabricates a perfect 0 basis,
            # which hands every dYdX market a flawless structure score and hides real
            # basis. Leave index None so basis is simply unknown (dropped), not faked.
            snap.index_price = None
            snap.last_price = snap.mark_price
            snap.volume_24h = safe_float(d.get("volume24H"))
            snap.funding_rate = safe_float(d.get("nextFundingRate"))
            snap.funding_interval_hours = 1.0  # dYdX funds hourly
            snap.open_interest = safe_float(d.get("openInterest"))
            trades = d.get("trades24H")
            snap.trade_count = int(trades) if trades not in (None, "") else None
            chg = safe_float(d.get("priceChange24H"))  # absolute price move
            if chg is not None and snap.mark_price:
                denom = snap.mark_price - chg
                if denom:
                    snap.price_change_24h = chg / denom * 100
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
                    ob = await self._get(f"/v4/orderbooks/perpetualMarket/{m.symbol}")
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
