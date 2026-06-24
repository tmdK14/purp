"""External venue deep-link resolver.

Purp does not custody funds or place orders in V2 — it routes the trader to the
venue's own market page. This module is the single place that knows each venue's
URL shape, so links can be corrected here without touching the API or UI.

Two tiers, both returned by ``resolve_trade_link``:
  * a per-market DEEP link (lands on the exact instrument), when we are confident
    of the venue's URL format -> UI shows "Trade on <venue>".
  * a venue HOME link, when the deep format is uncertain -> UI shows "Open venue".
  * neither -> UI disables the button ("Trade link unavailable").

URL formats are best-effort and intentionally centralized; correct them here as
venues change their routes.
"""
from __future__ import annotations

from .asset_normalizer import canonical_base_asset

# Human-facing trading site per venue (NOT the API base_url). Used as the
# "Open venue" fallback when we can't build a confident per-market deep link.
VENUE_HOME: dict[str, str] = {
    "hyperliquid": "https://app.hyperliquid.xyz/trade",
    "bybit": "https://www.bybit.com/trade/usdt",
    "okx": "https://www.okx.com/trade-swap",
    "coinbase-intl": "https://www.coinbase.com/intl-derivatives",
    "dydx": "https://dydx.trade/trade",
    "trade-xyz": "https://app.hyperliquid.xyz/trade",
    "bitget": "https://www.bitget.com/futures/usdt",
    "kraken-futures": "https://futures.kraken.com/trade",
    "aster": "https://www.asterdex.com/en/trade/pro/futures",
    "lighter": "https://app.lighter.xyz/trade",
    "variational": "https://variational.io",
    "binance": "https://www.binance.com/en/futures",
}


def build_trade_url(venue_slug: str, symbol: str, base_asset: str | None = None) -> str | None:
    """Best-effort per-market deep link, or None if we don't have a confident format.

    `symbol` is the venue-native symbol (e.g. "SOLUSDT", "SOL-PERP", "SOL-USD").
    `base_asset` is the clean underlying when known (e.g. "SOL").
    """
    slug = (venue_slug or "").strip().lower()
    sym = (symbol or "").strip()
    base = (base_asset or canonical_base_asset(sym)).upper()
    if not slug or not base:
        return None

    if slug == "hyperliquid":
        # Hyperliquid trades by coin name.
        return f"https://app.hyperliquid.xyz/trade/{base}"
    if slug == "bybit":
        # USDT linear perps, e.g. .../trade/usdt/SOLUSDT
        return f"https://www.bybit.com/trade/usdt/{sym}"
    if slug == "okx":
        # Swap page uses lower-case "<base>-usdt-swap".
        return f"https://www.okx.com/trade-swap/{base.lower()}-usdt-swap"
    if slug == "dydx":
        # dYdX v4 trades by ticker, e.g. SOL-USD.
        ticker = sym if "-" in sym else f"{base}-USD"
        return f"https://dydx.trade/trade/{ticker}"
    if slug == "bitget":
        return f"https://www.bitget.com/futures/usdt/{sym}"
    if slug == "binance":
        return f"https://www.binance.com/en/futures/{sym}"
    if slug == "aster":
        # Aster is Binance-USD-M-shaped, so the symbol is e.g. "BTCUSDT".
        return f"https://www.asterdex.com/en/trade/pro/futures/{sym}"
    if slug == "lighter":
        # Lighter trades by coin (its symbol IS the base, e.g. "BTC").
        return f"https://app.lighter.xyz/trade/{base}"
    # coinbase-intl, trade-xyz (pre-IPO builder dex), variational, kraken-futures:
    # per-market URL format not confidently known -> venue home only ("Open venue").
    return None


def resolve_trade_link(venue_slug: str, symbol: str, base_asset: str | None = None) -> dict:
    """Resolve to a structured link the UI can branch on without guessing.

    Returns {trade_url, is_deep_link, venue_home}. `trade_url` is the deep link
    when available, else the venue home, else None (button disabled).
    """
    slug = (venue_slug or "").strip().lower()
    deep = build_trade_url(slug, symbol, base_asset)
    home = VENUE_HOME.get(slug)
    return {
        "trade_url": deep or home,
        "is_deep_link": deep is not None,
        "venue_home": home,
    }
