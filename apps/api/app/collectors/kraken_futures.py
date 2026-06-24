"""Kraken Futures connector — pre-IPO perps only.

Kraken lists pre-IPO perpetuals (SPCX, OPENAI, ANTHROPIC) on Kraken Futures. As
with the other pre-IPO sources we surface only the curated subset, not Kraken's
whole crypto-futures board.

Public REST (no auth): the single tickers call carries everything we need —
price, mark, OI, funding, 24h change, top of book.
  GET /derivatives/api/v3/tickers

Kraken marks equity-style symbols with a trailing lowercase 'x' (pair "SPCXx:USD",
symbol "PF_SPCXXUSD"), so we recover the company ticker from the pair.
"""
from __future__ import annotations

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, safe_float
from .preipo import is_pre_ipo


class KrakenFuturesAdapter(BasePerpAdapter):
    venue_slug = "kraken-futures"
    venue_name = "Kraken"
    venue_type = "CEX"
    base_url = "https://futures.kraken.com"

    @staticmethod
    def _base_from_pair(pair: str) -> str:
        # "SPCXx:USD" -> "SPCX" (strip the equity 'x' marker).
        head = (pair or "").split(":")[0]
        if head.endswith("x"):
            head = head[:-1]
        return head.upper()

    async def _tickers(self) -> list[dict]:
        resp = await self.client.get(self.base_url + "/derivatives/api/v3/tickers")
        resp.raise_for_status()
        return resp.json().get("tickers", [])

    async def fetch_markets(self) -> list[NormalizedMarket]:
        markets: list[NormalizedMarket] = []
        for t in await self._tickers():
            if t.get("tag") != "perpetual" or t.get("suspended"):
                continue
            base = self._base_from_pair(t.get("pair", ""))
            if not is_pre_ipo(base):
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=t.get("symbol", base),  # e.g. "PF_SPCXXUSD"
                    base_asset=base,
                    quote_asset="USD",
                    contract_type="linear",
                    margin_asset="USD",
                    asset_class="pre_ipo",
                )
            )
        return markets

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        by_symbol = {t.get("symbol"): t for t in await self._tickers()}

        snaps: list[NormalizedSnapshot] = []
        for m in markets:
            s = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            t = by_symbol.get(m.symbol)
            if t:
                s.mark_price = safe_float(t.get("markPrice")) or safe_float(t.get("last"))
                s.last_price = safe_float(t.get("last"))
                s.index_price = safe_float(t.get("indexPrice"))
                # Kraken's `fundingRate` is ABSOLUTE (quote currency per contract),
                # NOT a fraction — it scales with price, so the fractional rate is
                # fundingRate / markPrice. Kraken funds HOURLY. Using the raw value
                # at an 8h interval produced absurd APRs (e.g. ANTHROPIC ~-1234%).
                abs_funding = safe_float(t.get("fundingRate"))
                if abs_funding is not None and s.mark_price:
                    s.funding_rate = abs_funding / s.mark_price
                s.funding_interval_hours = 1.0
                s.volume_24h = safe_float(t.get("volumeQuote"))  # 24h quote (USD) volume
                s.open_interest = safe_float(t.get("openInterest"))
                s.price_change_24h = safe_float(t.get("change24h"))  # already percent
                s.best_bid = safe_float(t.get("bid"))
                s.best_ask = safe_float(t.get("ask"))
                s.bid_size = safe_float(t.get("bidSize"))
                s.ask_size = safe_float(t.get("askSize"))
                if s.open_interest is not None and s.mark_price is not None:
                    s.open_interest_usd = s.open_interest * s.mark_price
            snaps.append(s)
        return snaps
