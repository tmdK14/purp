"""Base connector/adapter interface.

Every venue (CEX or DEX) is a plugin that normalizes its API into the same
internal shape. This is the heart of the "universal router" design: the rest of
the system never sees venue-specific payloads.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import httpx


@dataclass
class NormalizedMarket:
    venue_slug: str
    symbol: str
    base_asset: str
    quote_asset: str
    contract_type: str = "linear"  # linear | inverse
    market_type: str = "perp"
    margin_asset: str = ""
    # "crypto" (default) or "pre_ipo" (private-company valuation perps). Lets the
    # feed and scoring segregate fundamentally different asset classes.
    asset_class: str = "crypto"
    # Funding cadence, when the venue exposes it per-market (e.g. Bybit funds some
    # pairs 4-hourly, others 8-hourly). Adapters that know it set it here so the
    # snapshot annualizes funding correctly; None = let the snapshot default apply.
    funding_interval_hours: Optional[float] = None


@dataclass
class NormalizedSnapshot:
    """One point-in-time observation of a single market, fully normalized."""

    venue_slug: str
    symbol: str

    # price block
    mark_price: Optional[float] = None
    last_price: Optional[float] = None
    index_price: Optional[float] = None

    # funding
    funding_rate: Optional[float] = None
    predicted_funding_rate: Optional[float] = None
    funding_interval_hours: float = 8.0

    # open interest
    open_interest: Optional[float] = None
    open_interest_usd: Optional[float] = None

    # volume
    volume_24h: Optional[float] = None
    price_change_24h: Optional[float] = None

    # order book
    best_bid: Optional[float] = None
    best_ask: Optional[float] = None
    bid_size: Optional[float] = None
    ask_size: Optional[float] = None
    depth_10bps_bid: Optional[float] = None
    depth_10bps_ask: Optional[float] = None
    depth_50bps_bid: Optional[float] = None
    depth_50bps_ask: Optional[float] = None

    # flow (optional, may be absent)
    taker_buy_volume: Optional[float] = None
    taker_sell_volume: Optional[float] = None
    trade_count: Optional[int] = None

    errors: list[str] = field(default_factory=list)


class BasePerpAdapter:
    venue_slug: str = "base"
    venue_name: str = "Base"
    venue_type: str = "CEX"
    base_url: str = ""

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def fetch_markets(self) -> list[NormalizedMarket]:  # pragma: no cover - interface
        raise NotImplementedError

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: Optional[int] = 0
    ) -> list[NormalizedSnapshot]:
        """Collect a normalized snapshot for each market.

        Adapters fetch venue-wide tickers/OI/funding in bulk (one or two calls for
        ALL pairs), then fetch per-symbol order books only for the top
        `orderbook_top_n` pairs by 24h volume (0 = all, None = skip order books
        entirely — the "fast" ticker-only pass). Must degrade gracefully: a failure
        on one field/symbol must not abort the whole collection.
        """
        raise NotImplementedError

    # Granular helpers (per the requested interface). Adapters may override.
    async def fetch_tickers(self):  # pragma: no cover - optional
        raise NotImplementedError

    async def fetch_orderbook(self, symbol: str):  # pragma: no cover - optional
        raise NotImplementedError

    async def fetch_open_interest(self, symbol: str):  # pragma: no cover - optional
        raise NotImplementedError

    async def fetch_funding(self, symbol: str):  # pragma: no cover - optional
        raise NotImplementedError


def compute_depth(levels: list[tuple[float, float]], mid: float, bps: float) -> float:
    """Sum notional size (price*qty) for book levels within `bps` of mid.

    `levels` is a list of (price, qty). Works for both bid and ask sides since we
    only compare absolute distance from mid.
    """
    if not mid or mid <= 0:
        return 0.0
    band = mid * (bps / 10000.0)
    total = 0.0
    for price, qty in levels:
        if abs(price - mid) <= band:
            total += price * qty
    return total


def safe_float(value, default: Optional[float] = None) -> Optional[float]:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def get_adapters(slugs: list[str], client: httpx.AsyncClient) -> list[BasePerpAdapter]:
    from .aster import AsterAdapter
    from .binance import BinanceAdapter
    from .bitget import BitgetAdapter
    from .bybit import BybitAdapter
    from .coinbase_intl import CoinbaseIntlAdapter
    from .drift import DriftAdapter
    from .dydx import DydxAdapter
    from .hyperliquid import HyperliquidAdapter
    from .kraken_futures import KrakenFuturesAdapter
    from .lighter import LighterAdapter
    from .trade_xyz import TradeXyzAdapter
    from .variational import VariationalAdapter

    registry: dict[str, type[BasePerpAdapter]] = {
        BinanceAdapter.venue_slug: BinanceAdapter,
        BybitAdapter.venue_slug: BybitAdapter,
        HyperliquidAdapter.venue_slug: HyperliquidAdapter,
        DydxAdapter.venue_slug: DydxAdapter,
        AsterAdapter.venue_slug: AsterAdapter,
        LighterAdapter.venue_slug: LighterAdapter,
        VariationalAdapter.venue_slug: VariationalAdapter,
        DriftAdapter.venue_slug: DriftAdapter,
        TradeXyzAdapter.venue_slug: TradeXyzAdapter,
        CoinbaseIntlAdapter.venue_slug: CoinbaseIntlAdapter,
        BitgetAdapter.venue_slug: BitgetAdapter,
        KrakenFuturesAdapter.venue_slug: KrakenFuturesAdapter,
    }
    adapters: list[BasePerpAdapter] = []
    for slug in slugs:
        cls = registry.get(slug)
        if cls is not None:
            adapters.append(cls(client))
    return adapters
