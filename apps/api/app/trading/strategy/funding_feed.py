"""Funding-harvest data acquisition (transport-injected, fail-closed).

This is the ONLY module in the funding-harvest engine that performs HTTP. It
combines three Robinhood-Chain Lighter reads into one typed
:class:`FundingObservation` per market:

* ``orderBookDetails``  -> identity, status, precision, venue floors, volume;
* ``fundings``          -> the recent hourly funding samples (signed + averaged);
* ``orderBookOrders``   -> top-of-book best bid/ask, spread, and dollar depth.

Every monetary / rate value is parsed into an exact :class:`~decimal.Decimal`;
a ``float`` is rejected rather than coerced (a binary artefact must never enter
a price/size/rate we would act on).

Fail-closed is the whole design: a market whose funding or book cannot be read,
or which parses malformed, is **omitted** from the result. It is never assumed
to have zero funding or to be tradeable. The transport (an injected object with
an ``async get(path, *, params=...)`` method — e.g. ``LighterReadClient``) is the
sole I/O dependency; importing this module performs no network and reads no env.

Direction convention (verified on the venue): ``direction == "long"`` means
longs pay, so a SHORT receives; ``direction == "short"`` means shorts pay, so a
LONG receives. The signed hourly rate is therefore
``signed = rate * (+1 if direction == "long" else -1)`` — a POSITIVE signed rate
means a SHORT position receives.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Protocol, Sequence

from app.venues.lighter.types import MalformedMarketMeta, MarketMeta

__all__ = [
    "FundingObservation",
    "FundingFeedError",
    "FundingTransport",
    "LONG_PAYS",
    "fetch_funding_observations",
]

# ``direction`` value meaning "longs pay" (so a short receives). Any other value
# is treated as "shorts pay" (a long receives): the signed rate flips sign.
LONG_PAYS = "long"

_BPS = Decimal(10000)


class FundingFeedError(ValueError):
    """A funding read could not be parsed into a usable observation.

    Sanitised: carries only a field/shape description, never a token, URL, or
    response body. Raised per-market and swallowed by the fetcher (fail-closed),
    so a malformed or unreadable market is omitted rather than defaulted.
    """


class FundingTransport(Protocol):
    """The injected read transport (``LighterReadClient`` satisfies it)."""

    async def get(self, path: str, *, params: Mapping[str, Any] | None = ...) -> dict:
        ...


@dataclass(frozen=True, slots=True)
class FundingObservation:
    """One market's funding + microstructure snapshot (all money is ``Decimal``).

    Structurally satisfies ``purp_trading_core.precision.MarketMetaLike`` via its
    ``size_decimals`` / ``price_decimals`` / ``min_base_amount`` /
    ``min_quote_amount`` fields, so it can be handed straight to the precision
    quantisers by the pure decision layer.
    """

    market_id: int
    symbol: str
    signed_hourly_rate: Decimal
    samples: int
    spread_bps: Decimal
    top_depth_usd: Decimal
    daily_volume_usd: Decimal
    size_decimals: int
    price_decimals: int
    min_base_amount: Decimal
    min_quote_amount: Decimal
    best_bid: Decimal
    best_ask: Decimal
    status: str

    def __post_init__(self) -> None:
        if not isinstance(self.market_id, int) or isinstance(self.market_id, bool):
            raise TypeError("market_id must be an int")
        if not isinstance(self.symbol, str) or not self.symbol:
            raise ValueError("symbol must be a non-empty string")
        if not isinstance(self.status, str):
            raise TypeError("status must be a string")
        if not isinstance(self.samples, int) or isinstance(self.samples, bool):
            raise TypeError("samples must be an int")
        if self.samples < 0:
            raise ValueError("samples must be >= 0")
        for name in ("size_decimals", "price_decimals"):
            v = getattr(self, name)
            if not isinstance(v, int) or isinstance(v, bool):
                raise TypeError(f"{name} must be an int")
            if v < 0:
                raise ValueError(f"{name} must be >= 0")
        for name in (
            "signed_hourly_rate",
            "spread_bps",
            "top_depth_usd",
            "daily_volume_usd",
            "min_base_amount",
            "min_quote_amount",
            "best_bid",
            "best_ask",
        ):
            v = getattr(self, name)
            if isinstance(v, float):
                raise TypeError(f"{name} must not be a float")
            if not isinstance(v, Decimal):
                raise TypeError(f"{name} must be a Decimal")
            if not v.is_finite():
                raise ValueError(f"{name} must be finite")


def _dec(value: object, field: str) -> Decimal:
    """Parse a wire value into an exact ``Decimal``.

    A JSON float is converted via ``str`` (its shortest round-trip repr) rather
    than rejected. The no-floats rule exists to keep binary artefacts out of OUR
    money ARITHMETIC -- it must not be applied to the venue's wire format, which
    genuinely encodes ``daily_quote_token_volume`` and ``last_trade_price`` as
    JSON numbers. Rejecting them dropped EVERY market, and the feed then
    returned an empty list that read as a plausible "no opportunity" decision
    rather than the total data failure it was.

    Booleans are still rejected: ``True`` is an ``int`` in Python and silently
    becoming ``Decimal(1)`` would be a real coercion bug.
    """
    if isinstance(value, bool):
        raise FundingFeedError(f"field {field!r} must not be a bool")
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise FundingFeedError(f"field {field!r} must be finite")
        return Decimal(str(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise FundingFeedError(f"field {field!r} must be finite")
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation as exc:
            raise FundingFeedError(f"field {field!r} is not a decimal") from exc
        if not parsed.is_finite():
            raise FundingFeedError(f"field {field!r} must be finite")
        return parsed
    raise FundingFeedError(f"field {field!r} has unsupported type")


def _require(mapping: object, key: str) -> Any:
    if not isinstance(mapping, Mapping) or key not in mapping:
        raise FundingFeedError(f"missing required field {key!r}")
    return mapping[key]


#: The venue expresses `rate` in PERCENT, not as a fraction. Verified against the
#: same payload's `value` field: value / price * 100 == rate (ETH:
#: 0.02274744 / 1891.22 * 100 = 0.0012028 vs a stated rate of 0.0012). Treating
#: it as a fraction overstates funding by 100x and turns a ~10%/yr carry into an
#: apparent ~1000%/yr one -- which is the difference between "no edge" and a
#: strategy that looks compelling on paper and loses to the spread in practice.
_RATE_PERCENT_DIVISOR = Decimal(100)


def _signed_average_rate(entries: Sequence[Any]) -> tuple[Decimal, int]:
    """Average the signed hourly rate over the returned funding samples.

    ``signed = (rate / 100) * (+1 if direction == 'long' else -1)`` per sample,
    then the arithmetic mean. The division converts the venue's PERCENT wire
    value into the true fraction the carry maths assumes. Returns
    ``(avg_signed_rate, sample_count)``.
    """
    total = Decimal(0)
    count = 0
    for entry in entries:
        rate = _dec(_require(entry, "rate"), "rate")
        direction = _require(entry, "direction")
        if not isinstance(direction, str):
            raise FundingFeedError("field 'direction' must be a string")
        sign = Decimal(1) if direction == LONG_PAYS else Decimal(-1)
        total += (rate / _RATE_PERCENT_DIVISOR) * sign
        count += 1
    if count == 0:
        raise FundingFeedError("no funding samples returned")
    return (total / Decimal(count), count)


def _best_of_book(book: Mapping[str, Any]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return ``(best_bid, best_ask, spread_bps, top_depth_usd)`` from a book.

    ``top_depth_usd`` is the *binding* top-of-book dollar depth: the smaller of
    the best-bid and best-ask notionals, i.e. the size we could actually clear at
    the touch. A crossed or non-positive book is rejected (fail-closed).
    """
    asks = _require(book, "asks")
    bids = _require(book, "bids")
    if not isinstance(asks, Sequence) or not isinstance(bids, Sequence):
        raise FundingFeedError("order book 'asks'/'bids' must be lists")
    if not asks or not bids:
        raise FundingFeedError("order book has an empty side")
    best_ask = _dec(_require(asks[0], "price"), "ask_price")
    ask_amt = _dec(_require(asks[0], "remaining_base_amount"), "ask_amount")
    best_bid = _dec(_require(bids[0], "price"), "bid_price")
    bid_amt = _dec(_require(bids[0], "remaining_base_amount"), "bid_amount")
    if best_bid <= 0 or best_ask <= 0:
        raise FundingFeedError("order book has a non-positive touch price")
    if best_ask <= best_bid:
        raise FundingFeedError("order book is crossed or locked")
    mid = (best_bid + best_ask) / Decimal(2)
    spread_bps = (best_ask - best_bid) / mid * _BPS
    top_depth_usd = min(bid_amt * best_bid, ask_amt * best_ask)
    return (best_bid, best_ask, spread_bps, top_depth_usd)


#: Seconds spanned by one sample at a given feed resolution.
_RESOLUTION_SECONDS = {"1h": 3600, "4h": 4 * 3600, "1d": 24 * 3600}


def _funding_window(
    resolution: str, count_back: int, *, now_ms: int | None = None
) -> tuple[int, int]:
    """Return ``(end_ms, start_ms)`` covering ``count_back`` samples.

    A generous multiplier is applied so a venue that returns slightly fewer
    points than requested still yields enough samples to average.
    """
    step = _RESOLUTION_SECONDS.get(resolution)
    if step is None:
        raise FundingFeedError(f"unsupported funding resolution {resolution!r}")
    end_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    start_ms = end_ms - (step * max(1, int(count_back)) * 3) * 1000
    return end_ms, start_ms


async def _observe_market(
    transport: FundingTransport,
    detail: Mapping[str, Any],
    *,
    resolution: str,
    count_back: int,
    order_book_limit: int,
    now_ms: int | None = None,
) -> FundingObservation:
    """Build one :class:`FundingObservation`; raises to signal 'omit this market'."""
    try:
        meta = MarketMeta.from_order_book_detail(detail)
    except MalformedMarketMeta as exc:
        raise FundingFeedError("orderBookDetails entry malformed") from exc
    daily_volume = _dec(
        _require(detail, "daily_quote_token_volume"), "daily_quote_token_volume"
    )

    # The venue REQUIRES a real timestamp window: empty strings return
    # `20001 invalid param`, which omitted every market and made the feed return
    # an empty list that read as a plausible "no opportunity" instead of a total
    # data failure. The window is derived from the requested resolution so it
    # always covers count_back samples.
    end_ms, start_ms = _funding_window(resolution, count_back, now_ms=now_ms)
    funding_body = await transport.get(
        "fundings",
        params={
            "market_id": meta.market_id,
            "resolution": resolution,
            "start_timestamp": start_ms,
            "end_timestamp": end_ms,
            "count_back": count_back,
        },
    )
    entries = funding_body.get("fundings") if isinstance(funding_body, Mapping) else None
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise FundingFeedError("fundings response missing 'fundings' list")
    signed_rate, samples = _signed_average_rate(entries)

    book = await transport.get(
        "orderBookOrders",
        params={"market_id": meta.market_id, "limit": order_book_limit},
    )
    if not isinstance(book, Mapping):
        raise FundingFeedError("orderBookOrders response is not a mapping")
    best_bid, best_ask, spread_bps, top_depth_usd = _best_of_book(book)

    return FundingObservation(
        market_id=meta.market_id,
        symbol=meta.symbol,
        signed_hourly_rate=signed_rate,
        samples=samples,
        spread_bps=spread_bps,
        top_depth_usd=top_depth_usd,
        daily_volume_usd=daily_volume,
        size_decimals=meta.size_decimals,
        price_decimals=meta.price_decimals,
        min_base_amount=meta.min_base_amount,
        min_quote_amount=meta.min_quote_amount,
        best_bid=best_bid,
        best_ask=best_ask,
        status=meta.status,
    )


async def fetch_funding_observations(
    transport: FundingTransport,
    *,
    resolution: str = "1h",
    count_back: int = 8,
    order_book_limit: int = 10,
    market_ids: frozenset[int] | set[int] | None = None,
) -> list[FundingObservation]:
    """Fetch one :class:`FundingObservation` per readable market (fail-closed).

    Lists markets via ``orderBookDetails``; for each, reads ``fundings`` and
    ``orderBookOrders``. A market that errors or parses malformed is OMITTED —
    never defaulted to zero funding or assumed tradeable. ``market_ids``, when
    given, restricts the scan to those venue market ids.

    Only the top-level market listing propagates transport errors; per-market
    failures are contained so one bad market cannot blind the whole scan.
    """
    details_body = await transport.get("orderBookDetails")
    entries = (
        details_body.get("order_book_details")
        if isinstance(details_body, Mapping)
        else None
    )
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise FundingFeedError("orderBookDetails response missing 'order_book_details'")

    observations: list[FundingObservation] = []
    for detail in entries:
        if market_ids is not None:
            raw_id = detail.get("market_id") if isinstance(detail, Mapping) else None
            if not isinstance(raw_id, int) or raw_id not in market_ids:
                continue
        try:
            obs = await _observe_market(
                transport,
                detail,
                resolution=resolution,
                count_back=count_back,
                order_book_limit=order_book_limit,
            )
        except FundingFeedError:
            # Fail-closed: this market is unreadable/malformed -> omit it.
            continue
        except Exception:  # pragma: no cover - transport-specific
            # Any transport/venue error for a single market omits ONLY that
            # market; it is never defaulted tradeable.
            continue
        observations.append(obs)
    return observations
