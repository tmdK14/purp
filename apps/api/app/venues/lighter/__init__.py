"""Lighter (Robinhood Chain) venue types and precision helpers.

See ``docs/live-trading/lighter-api-contract.md`` for the pinned wire contract.
The venue speaks integer *ticks*; the Purp domain speaks exact ``Decimal``
quantities. :mod:`app.venues.lighter.precision` converts between the two, and
:mod:`app.venues.lighter.types` models the wire DTOs.
"""

from app.venues.lighter.types import (
    MalformedMarketMeta,
    MalformedVenuePayload,
    MarketMeta,
    VenueBalance,
    VenueFill,
    VenueOrderView,
    VenuePosition,
    by_market_id,
    parse_order_book_details,
)
from app.venues.lighter.precision import (
    BelowVenueMinimum,
    ExceedsApprovedLimit,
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
    "MalformedMarketMeta",
    "MalformedVenuePayload",
    "MarketMeta",
    "VenueBalance",
    "VenueFill",
    "VenueOrderView",
    "VenuePosition",
    "by_market_id",
    "parse_order_book_details",
    "BelowVenueMinimum",
    "ExceedsApprovedLimit",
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
