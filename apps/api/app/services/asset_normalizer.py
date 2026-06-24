"""Canonical base-asset key so the same underlying can be compared across venues.

Markets are stored with venue-specific symbols:

    hyperliquid:SOL-PERP        bybit:SOLUSDT       dydx:SOL-USD
    okx:SOL-USDT-SWAP           bitget:SOLUSDT      kraken-futures:PF_SOLUSD

To answer "where should I trade SOL?" we need all of those to collapse to a
single key. The DB usually already has a clean `base_asset` (Bybit baseCoin,
Hyperliquid coin name, dYdX ticker prefix), so we trust that when present and
only parse the symbol as a fallback.

This is deliberately small and robust, not a full instrument taxonomy — V2 only
needs reliable grouping by underlying.
"""
from __future__ import annotations

import re

# Quote / settlement tokens and contract suffixes that may be glued onto a base
# ticker when there is no separator (e.g. "SOLUSDT"). Order matters: try the
# longest first so "USDT" is stripped before "USD".
_QUOTE_TOKENS = ("USDT", "USDC", "USDE", "BUSD", "TUSD", "USD", "PERP")

_SEPARATORS = re.compile(r"[/:\-_]")


def canonical_base_asset(symbol: str, existing_base_asset: str | None = None) -> str:
    """Return the canonical, upper-cased base asset for a market.

    Prefers a trustworthy `existing_base_asset` from the DB; otherwise parses the
    venue symbol by taking the segment before the first separator and stripping a
    trailing quote/settlement token. Always returns a non-empty string when given
    any non-empty input (falls back to the cleaned symbol itself).
    """
    if existing_base_asset and existing_base_asset.strip():
        return existing_base_asset.strip().upper()

    s = (symbol or "").strip().upper()
    if not s:
        return ""

    # "SOL-USDT-SWAP" / "SOL/USD:USD" / "SOL-PERP" -> head segment "SOL".
    head = _SEPARATORS.split(s)[0]

    # Glued quote token, e.g. "SOLUSDT" -> "SOL". Guard against eating the whole
    # ticker (a market literally named "USD" stays "USD").
    for q in _QUOTE_TOKENS:
        if head != q and head.endswith(q) and len(head) > len(q):
            return head[: -len(q)]
    return head
