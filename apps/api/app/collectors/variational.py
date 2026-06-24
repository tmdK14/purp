"""Variational (Omni) connector (public stats API).

One endpoint returns everything in a single call:
  GET /metadata/stats  ->  {..., "listings": [ {ticker, mark_price, volume_24h,
       open_interest:{long_open_interest, short_open_interest}, funding_rate,
       funding_interval_s, base_spread_bps, quotes:{base:{bid,ask}, ...}}, ... ]}

Open interest is reported in USD notional (long + short). Best bid/ask come from
`quotes.base`, so no per-symbol order-book call is needed. All values are strings.
"""
from __future__ import annotations

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, safe_float


class VariationalAdapter(BasePerpAdapter):
    venue_slug = "variational"
    venue_name = "Variational"
    venue_type = "DEX"
    base_url = "https://omni-client-api.prod.ap-northeast-1.variational.io"

    async def _get(self, path: str):
        resp = await self.client.get(self.base_url + path)
        resp.raise_for_status()
        return resp.json()

    async def fetch_markets(self) -> list[NormalizedMarket]:
        data = await self._get("/metadata/stats")
        markets: list[NormalizedMarket] = []
        for listing in data.get("listings", []):
            ticker = listing.get("ticker", "")
            if not ticker:
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=ticker,
                    base_asset=ticker,
                    quote_asset="USDC",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._get("/metadata/stats")
        by_ticker = {l.get("ticker"): l for l in data.get("listings", [])}

        snaps: list[NormalizedSnapshot] = []
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            listing = by_ticker.get(m.symbol, {})
            snap.mark_price = safe_float(listing.get("mark_price"))
            snap.index_price = snap.mark_price
            snap.last_price = snap.mark_price
            snap.volume_24h = safe_float(listing.get("volume_24h"))
            interval_s = safe_float(listing.get("funding_interval_s"))
            interval_hours = interval_s / 3600.0 if interval_s else 8.0
            snap.funding_interval_hours = interval_hours
            # Variational reports funding_rate ALREADY ANNUALIZED (a fraction:
            # BTC 0.0237 = 2.37% APR). The rest of the system stores a PER-INTERVAL
            # rate and annualizes it downstream, so convert here — otherwise the
            # rate gets annualized twice (~1095x) and shows as e.g. -50,000% APR.
            annual = safe_float(listing.get("funding_rate"))
            if annual is not None:
                periods_per_year = (24.0 / interval_hours) * 365.0
                snap.funding_rate = annual / periods_per_year if periods_per_year else annual

            oi = listing.get("open_interest") or {}
            long_oi = safe_float(oi.get("long_open_interest")) or 0.0
            short_oi = safe_float(oi.get("short_open_interest")) or 0.0
            oi_usd = long_oi + short_oi  # reported in USD notional
            if oi_usd:
                snap.open_interest_usd = oi_usd
                if snap.mark_price:
                    snap.open_interest = oi_usd / snap.mark_price

            quote = (listing.get("quotes") or {}).get("base") or {}
            snap.best_bid = safe_float(quote.get("bid"))
            snap.best_ask = safe_float(quote.get("ask"))
            snaps.append(snap)

        return snaps
