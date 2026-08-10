"""Read-only market-metadata provider tests (non-submitting proposal path).

Fixture-backed via ``httpx.MockTransport`` — no network, no credentials, no
signer. Proves: a known public market resolves with authoritative precision;
unknown market, upstream failure, malformed payload, and symbol mismatch all
fail closed; the read requires no ``Authorization`` header (no signer/auth); and
the provider is constructed from a base URL alone (no execution configuration).
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

import httpx
import pytest

from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.venues.lighter.config import lighter_base_url
from app.venues.lighter.market_meta_provider import ReadOnlyMarketMetaProvider

FIX = pathlib.Path(__file__).resolve().parents[2] / "fixtures" / "lighter"


def _order_book_details() -> dict:
    return json.loads((FIX / "order_book_details.json").read_text(encoding="utf-8"))


def _provider(handler, **kwargs) -> ReadOnlyMarketMetaProvider:
    return ReadOnlyMarketMetaProvider(
        base_url=lighter_base_url("mainnet"),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def _ok_handler(calls: list[httpx.Request] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        assert request.url.path.endswith("/orderBookDetails")
        return httpx.Response(200, json=_order_book_details())

    return handler


def test_known_market_resolves_with_authoritative_precision() -> None:
    meta = _provider(_ok_handler()).resolve(1, "BTC")
    assert meta.market_id == 1
    assert meta.symbol == "BTC"
    assert meta.price_decimals == 1
    assert meta.size_decimals == 5
    assert meta.min_base_amount == Decimal("0.00020")
    assert isinstance(meta.min_base_amount, Decimal)


def test_read_requires_no_authorization_header() -> None:
    """A public read: no signer, no token, no auth header ever sent."""
    seen: list[httpx.Request] = []
    _provider(_ok_handler(seen)).resolve(1, "BTC")
    assert seen, "expected one upstream read"
    for request in seen:
        assert "authorization" not in {k.lower() for k in request.headers.keys()}


def test_unknown_market_fails_closed() -> None:
    with pytest.raises(LiveApiError) as raised:
        _provider(_ok_handler()).resolve(9999, "NOPE")
    assert raised.value.code == LiveErrorCode.EXTERNAL_GATE_BLOCKED


def test_symbol_mismatch_fails_closed() -> None:
    # market_id 1 is BTC on the venue; a caller claiming ETH must be rejected.
    with pytest.raises(LiveApiError) as raised:
        _provider(_ok_handler()).resolve(1, "ETH")
    assert raised.value.code == LiveErrorCode.EXTERNAL_GATE_BLOCKED


def test_upstream_outage_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"code": 503, "message": "down"})

    with pytest.raises(LiveApiError) as raised:
        _provider(handler).resolve(1, "BTC")
    assert raised.value.code == LiveErrorCode.EXTERNAL_GATE_BLOCKED


def test_transport_error_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(LiveApiError) as raised:
        _provider(handler).resolve(1, "BTC")
    assert raised.value.code == LiveErrorCode.EXTERNAL_GATE_BLOCKED


def test_malformed_payload_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200})  # no order_book_details

    with pytest.raises(LiveApiError) as raised:
        _provider(handler).resolve(1, "BTC")
    assert raised.value.code == LiveErrorCode.EXTERNAL_GATE_BLOCKED


def test_cache_coalesces_reads_within_ttl() -> None:
    calls: list[httpx.Request] = []
    provider = _provider(_ok_handler(calls), cache_ttl_seconds=300.0)
    provider.resolve(1, "BTC")
    provider.resolve(1, "BTC")
    provider.resolve(2, "SOL")
    assert len(calls) == 1  # one upstream fetch served all three resolves


def test_provider_needs_no_execution_configuration() -> None:
    """Construction requires only a base URL: no signer/account/api-key/env flag."""
    provider = ReadOnlyMarketMetaProvider(base_url=lighter_base_url("mainnet"))
    assert provider._base_url == "https://api.rh.lighter.xyz"
