"""Tests for funding-harvest data acquisition (offline, injected transport).

No network: a ``FakeTransport`` serves canned per-path responses. The suite
proves the fail-closed contract — an unreadable or malformed market is OMITTED,
never defaulted to zero funding or assumed tradeable — and that every parsed
money/rate value is an exact ``Decimal``.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from app.trading.strategy.funding_feed import (
    FundingFeedError,
    _dec,
    FundingObservation,
    fetch_funding_observations,
)


def _detail(market_id: int, symbol: str, *, volume: str = "100000", status: str = "active") -> dict:
    return {
        "market_id": market_id,
        "symbol": symbol,
        "status": status,
        "supported_size_decimals": 3,
        "supported_price_decimals": 2,
        "min_base_amount": "0.001",
        "min_quote_amount": "10",
        "taker_fee": "0.0000",
        "maker_fee": "0.0000",
        "daily_quote_token_volume": volume,
    }


def _funding(rate: str, direction: str, *, n: int = 3) -> dict:
    return {
        "fundings": [
            {"timestamp": 3600 * i, "value": rate, "rate": rate, "direction": direction}
            for i in range(n)
        ]
    }


def _book(bid: str, ask: str, *, bid_amt: str = "50", ask_amt: str = "50") -> dict:
    return {
        "asks": [{"price": ask, "remaining_base_amount": ask_amt}],
        "bids": [{"price": bid, "remaining_base_amount": bid_amt}],
    }


class FakeTransport:
    """Injected read transport; per-path canned bodies or exceptions to raise."""

    def __init__(self, *, details, fundings: dict, books: dict) -> None:
        self._details = details
        self._fundings = fundings
        self._books = books
        self.calls: list[tuple[str, dict | None]] = []

    async def get(self, path: str, *, params=None) -> dict:
        self.calls.append((path, params))
        if path == "orderBookDetails":
            if isinstance(self._details, Exception):
                raise self._details
            return self._details
        assert params is not None
        mid = params["market_id"]
        table = self._fundings if path == "fundings" else self._books
        value = table[mid]
        if isinstance(value, Exception):
            raise value
        return value


def _run(transport, **kwargs) -> list[FundingObservation]:
    return asyncio.run(fetch_funding_observations(transport, **kwargs))


# --------------------------------------------------------------------------- #
# happy path
# --------------------------------------------------------------------------- #
def test_happy_path_builds_decimal_observation():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: _funding("0.0005", "long")},
        books={1: _book("100.00", "100.04")},
    )
    obs = _run(t)
    assert len(obs) == 1
    o = obs[0]
    assert o.symbol == "AAA"
    assert o.samples == 3
    assert o.signed_hourly_rate == Decimal("0.000005")  # direction long -> +
    assert o.daily_volume_usd == Decimal("100000")
    # depth = min(50*100, 50*100.04) = 5000
    assert o.top_depth_usd == Decimal("5000.00")
    for v in (
        o.signed_hourly_rate, o.spread_bps, o.top_depth_usd,
        o.daily_volume_usd, o.best_bid, o.best_ask,
        o.min_base_amount, o.min_quote_amount,
    ):
        assert isinstance(v, Decimal) and not isinstance(v, float)


# --------------------------------------------------------------------------- #
# direction -> signed rate convention
# --------------------------------------------------------------------------- #
def test_direction_long_is_positive_short_receives():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: _funding("0.0007", "long")},
        books={1: _book("100.00", "100.04")},
    )
    assert _run(t)[0].signed_hourly_rate == Decimal("0.000007")


def test_direction_short_is_negative_long_receives():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: _funding("0.0007", "short")},
        books={1: _book("100.00", "100.04")},
    )
    assert _run(t)[0].signed_hourly_rate == Decimal("-0.000007")


def test_signed_rate_is_averaged_over_samples():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: {"fundings": [
            {"timestamp": 0, "value": "0.0010", "rate": "0.0010", "direction": "long"},
            {"timestamp": 3600, "value": "0.0002", "rate": "0.0002", "direction": "long"},
        ]}},
        books={1: _book("100.00", "100.04")},
    )
    o = _run(t)[0]
    assert o.samples == 2
    assert o.signed_hourly_rate == Decimal("0.000006")  # (0.0010 + 0.0002) / 2


# --------------------------------------------------------------------------- #
# fail-closed: a bad market is OMITTED, not defaulted
# --------------------------------------------------------------------------- #
def test_funding_read_failure_omits_that_market_only():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA"), _detail(2, "BBB")]},
        fundings={1: _funding("0.0005", "long"), 2: RuntimeError("boom")},
        books={1: _book("100.00", "100.04"), 2: _book("100.00", "100.04")},
    )
    obs = _run(t)
    assert [o.symbol for o in obs] == ["AAA"]  # BBB omitted, not defaulted


def test_empty_funding_samples_omits_market():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: {"fundings": []}},
        books={1: _book("100.00", "100.04")},
    )
    assert _run(t) == []


def test_wire_floats_are_converted_exactly_not_rejected():
    """The venue encodes volume/price as JSON numbers, so floats must parse.

    Rejecting them dropped EVERY market and the feed returned an empty list that
    read as a plausible "no opportunity" instead of the total data failure it
    was. Conversion goes through ``str`` so the value is the shortest
    round-trip decimal, never a binary artefact.
    """
    assert _dec(0.0012, "rate") == Decimal("0.0012")
    assert _dec(332152.041492, "daily_volume_usd") == Decimal("332152.041492")
    # Exactness: the classic binary-artefact case must not appear.
    assert _dec(0.1, "rate") == Decimal("0.1")


def test_non_finite_and_bool_are_still_rejected():
    """Bools are ints in Python; silently becoming Decimal(1) would be a real bug."""
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(FundingFeedError):
            _dec(bad, "rate")
    with pytest.raises(FundingFeedError):
        _dec(True, "rate")


def test_malformed_detail_omits_market():
    bad = _detail(1, "AAA")
    del bad["daily_quote_token_volume"]
    t = FakeTransport(
        details={"order_book_details": [bad, _detail(2, "BBB")]},
        fundings={2: _funding("0.0005", "long")},
        books={2: _book("100.00", "100.04")},
    )
    assert [o.symbol for o in _run(t)] == ["BBB"]


def test_crossed_book_omits_market():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: _funding("0.0005", "long")},
        books={1: _book("100.04", "100.00")},  # bid > ask
    )
    assert _run(t) == []


def test_order_book_failure_omits_market():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA")]},
        fundings={1: _funding("0.0005", "long")},
        books={1: RuntimeError("no book")},
    )
    assert _run(t) == []


# --------------------------------------------------------------------------- #
# top-level listing failure is surfaced (feed is down)
# --------------------------------------------------------------------------- #
def test_missing_order_book_details_raises():
    t = FakeTransport(details={}, fundings={}, books={})
    with pytest.raises(FundingFeedError):
        _run(t)


def test_market_ids_filter_restricts_scan():
    t = FakeTransport(
        details={"order_book_details": [_detail(1, "AAA"), _detail(2, "BBB")]},
        fundings={1: _funding("0.0005", "long"), 2: _funding("0.0005", "long")},
        books={1: _book("100.00", "100.04"), 2: _book("100.00", "100.04")},
    )
    obs = _run(t, market_ids={2})
    assert [o.symbol for o in obs] == ["BBB"]
