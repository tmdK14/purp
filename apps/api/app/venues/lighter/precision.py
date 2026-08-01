"""Precision-safe conversion — re-exported from the shared trading-core package.

The implementation lives in ``purp_trading_core.precision`` so the API and the
isolated signer quantize identically. This shim preserves the historical
``app.venues.lighter.precision`` import path; ``MarketMeta`` structurally
satisfies the package's ``MarketMetaLike`` protocol.
"""
from purp_trading_core.precision import (  # noqa: F401
    BelowVenueMinimum,
    ExceedsApprovedLimit,
    MarketMetaLike,
    check_within_caps,
    enforce_minimums,
    price_to_ticks,
    quantize_buy_limit,
    quantize_sell_limit,
    quantize_size_down,
    size_to_ticks,
    ticks_to_price,
    ticks_to_size,
)

__all__ = [
    "BelowVenueMinimum",
    "ExceedsApprovedLimit",
    "MarketMetaLike",
    "check_within_caps",
    "enforce_minimums",
    "price_to_ticks",
    "quantize_buy_limit",
    "quantize_sell_limit",
    "quantize_size_down",
    "size_to_ticks",
    "ticks_to_price",
    "ticks_to_size",
]
