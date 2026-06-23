"""Curated registry of pre-IPO (private-company valuation) perp tickers.

Venues like trade.xyz (Hyperliquid HIP-3) and Coinbase International list pre-IPO
perps *alongside* tokenized public equities/commodities/FX, with no API flag that
distinguishes them. The set of notable private companies with a pre-IPO perp is
small and slow-changing, so we curate it here. A collector emits a market only if
its base ticker is in PRE_IPO_SYMBOLS, so adding an extra (not-yet-listed) name is
harmless — it is simply skipped until a venue actually lists it.

Keep this list to genuinely *private* companies. Remove a name once it IPOs (its
perp converts to a normal equity perp and belongs in the crypto/equities feed).
"""
from __future__ import annotations

# base ticker -> display company name + logo domain (for the frontend avatar).
PRE_IPO_COMPANIES: dict[str, dict[str, str]] = {
    "SPCX": {"name": "SpaceX", "domain": "spacex.com"},
    "OPENAI": {"name": "OpenAI", "domain": "openai.com"},
    "ANTHROPIC": {"name": "Anthropic", "domain": "anthropic.com"},
    "STRIPE": {"name": "Stripe", "domain": "stripe.com"},
    "DATABRICKS": {"name": "Databricks", "domain": "databricks.com"},
    "ZHIPU": {"name": "Zhipu AI", "domain": "zhipuai.cn"},
    "MINIMAX": {"name": "MiniMax", "domain": "minimaxi.com"},
    # NOTE: deliberately no "XAI" — it collides with the unrelated Xai gaming
    # token listed as a normal crypto perp on several venues (e.g. Bitget),
    # which would be miscategorised as pre-IPO. Re-add only with venue-scoped
    # disambiguation.
}

# Fast membership set used by collectors. Comparison is case-insensitive.
PRE_IPO_SYMBOLS: frozenset[str] = frozenset(PRE_IPO_COMPANIES)


def is_pre_ipo(base_ticker: str) -> bool:
    return (base_ticker or "").upper() in PRE_IPO_SYMBOLS
