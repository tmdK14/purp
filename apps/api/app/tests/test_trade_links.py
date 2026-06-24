"""Trade-link resolver."""
from __future__ import annotations

from app.services.trade_links import build_trade_url, resolve_trade_link


def test_known_deep_links():
    assert build_trade_url("hyperliquid", "SOL-PERP", "SOL") == "https://app.hyperliquid.xyz/trade/SOL"
    assert build_trade_url("bybit", "SOLUSDT", "SOL") == "https://www.bybit.com/trade/usdt/SOLUSDT"
    assert build_trade_url("okx", "SOL-USDT-SWAP", "SOL") == "https://www.okx.com/trade-swap/sol-usdt-swap"
    assert build_trade_url("dydx", "SOL-USD", "SOL") == "https://dydx.trade/trade/SOL-USD"
    assert build_trade_url("bitget", "SOLUSDT", "SOL") == "https://www.bitget.com/futures/usdt/SOLUSDT"
    # Verified patterns (asterdex.com publishes the first; Lighter URLs are indexed).
    assert build_trade_url("aster", "BTCUSDT", "BTC") == "https://www.asterdex.com/en/trade/pro/futures/BTCUSDT"
    assert build_trade_url("lighter", "BTC", "BTC") == "https://app.lighter.xyz/trade/BTC"


def test_base_asset_inferred_when_missing():
    # hyperliquid keys by base; resolver should derive it from the symbol.
    assert build_trade_url("hyperliquid", "SOLUSDT") == "https://app.hyperliquid.xyz/trade/SOL"


def test_uncertain_venue_has_no_deep_link_but_has_home():
    # trade.xyz / coinbase-intl per-market URL format is not confidently known.
    assert build_trade_url("trade-xyz", "SPCX", "SPCX") is None
    resolved = resolve_trade_link("trade-xyz", "SPCX", "SPCX")
    assert resolved["is_deep_link"] is False
    assert resolved["trade_url"] == resolved["venue_home"]  # falls back to "Open venue"
    assert resolved["trade_url"] is not None


def test_unknown_venue_is_unavailable():
    resolved = resolve_trade_link("nopesuch", "FOO", "FOO")
    assert resolved["trade_url"] is None
    assert resolved["is_deep_link"] is False


def test_resolve_prefers_deep_over_home():
    resolved = resolve_trade_link("bybit", "SOLUSDT", "SOL")
    assert resolved["is_deep_link"] is True
    assert resolved["trade_url"] == "https://www.bybit.com/trade/usdt/SOLUSDT"
