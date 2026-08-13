"""Fixture-backed Lighter read gateway tests (Plan 2).

Uses httpx.MockTransport with the sanitized fixtures — no network, no real
credentials. Authenticated reads go through a ReadAuthPort: the production
default fails closed; a test stub supplies a token so parsing logic is fully
exercised. All money/quantity comes back as Decimal. Follows the repo's
``asyncio.run`` convention (no asyncio auto-mode configured).
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from decimal import Decimal

import httpx
import pytest

from app.signer.port import ReadAuthUnavailable, UnavailableReadAuthPort
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.config import lighter_base_url
from app.venues.lighter.errors import (
    LighterAuthError,
    LighterRateLimited,
    LighterTemporaryOutage,
)
from app.venues.lighter.read_gateway import LighterReadGateway

FIX = pathlib.Path(__file__).resolve().parents[2] / "fixtures" / "lighter"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class StubReadAuth:
    """Test-only ReadAuthPort returning a fixed non-secret token."""

    def read_token(self, *, account_index: int, api_key_index: int) -> str:
        return f"ro:{account_index}:test"


def _gateway(handler, read_auth=None) -> LighterReadGateway:
    transport = httpx.MockTransport(handler)
    client = LighterReadClient(
        base_url=lighter_base_url("testnet"),
        http=httpx.AsyncClient(transport=transport),
    )
    return LighterReadGateway(client=client, read_auth=read_auth or StubReadAuth())


def test_config_selects_testnet_and_mainnet() -> None:
    assert lighter_base_url("testnet") == "https://api.rh-testnet.lighter.xyz"
    assert lighter_base_url("mainnet") == "https://api.rh.lighter.xyz"
    with pytest.raises(ValueError):
        lighter_base_url("paper")


def test_market_snapshot_is_public_and_decimal() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/orderBookDetails")
        return httpx.Response(200, json=_load("order_book_details.json"))

    markets = asyncio.run(_gateway(handler).get_market_snapshot())
    assert "BTC" in markets
    assert isinstance(markets["BTC"].min_base_amount, Decimal)
    assert markets["BTC"].size_decimals == 5


def test_account_snapshot_returns_balance_and_positions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_load("account_snapshot.json"))

    snap = asyncio.run(_gateway(handler).get_account_snapshot(account_index=900001))
    assert snap.balance.collateral == Decimal("1025.400000")
    assert len(snap.positions) == 1
    assert snap.positions[0].signed_size == Decimal("0.5000")


def test_list_recent_fills_dedupes_by_trade_id() -> None:
    """Fills now need market metadata to scale price/size, so route by path."""

    def handler(request: httpx.Request) -> httpx.Response:
        name = "order_book_details.json" if "orderBookDetails" in request.url.path             else "trades.json"
        return httpx.Response(200, json=_load(name))

    fills = asyncio.run(_gateway(handler).list_recent_fills(account_index=900001))
    assert len(fills) == 2
    assert sorted(f.trade_id for f in fills) == [700001, 700002]


def test_fill_side_is_resolved_from_our_account_not_a_flat_field() -> None:
    """A trade has two sides; ours is whichever account id matches.

    Parsing it as a flat single-sided row failed with "missing required field
    'order_index'" and stopped every fill from being ingested.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        name = "order_book_details.json" if "orderBookDetails" in request.url.path             else "trades.json"
        return httpx.Response(200, json=_load(name))

    fills = {f.trade_id: f for f in
             asyncio.run(_gateway(handler).list_recent_fills(account_index=900001))}
    sold = fills[700001]   # we are ask_account_id
    bought = fills[700002]  # we are bid_account_id
    assert sold.is_ask is True and sold.client_order_index == 100003
    assert bought.is_ask is False and bought.client_order_index == 100003


def test_get_order_finds_by_client_order_index() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "orderBookDetails" in request.url.path:
            return httpx.Response(200, json=_load("order_book_details.json"))
        return httpx.Response(200, json=_load("account_inactive_orders.json"))

    order = asyncio.run(
        _gateway(handler).get_order(account_index=900001, client_order_index=100003)
    )
    assert order is not None
    assert order.filled_base_ticks == 3000  # initial 5000 - remaining 2000
    assert order.status == "canceled"


def test_get_order_missing_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "orderBookDetails" in request.url.path:
            return httpx.Response(200, json=_load("order_book_details.json"))
        return httpx.Response(200, json=_load("account_inactive_orders.json"))

    order = asyncio.run(
        _gateway(handler).get_order(account_index=900001, client_order_index=999999)
    )
    assert order is None


def test_rate_limit_raises_with_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "2"},
                              json=_load("rate_limited_429.json"))

    with pytest.raises(LighterRateLimited) as ei:
        asyncio.run(_gateway(handler).get_market_snapshot())
    assert ei.value.retry_after == 2.0


def test_5xx_is_temporary_outage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    with pytest.raises(LighterTemporaryOutage):
        asyncio.run(_gateway(handler).get_market_snapshot())


def test_business_auth_error_maps_typed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 21109, "message": "api key not found"})

    with pytest.raises(LighterAuthError):
        asyncio.run(_gateway(handler).get_account_snapshot(account_index=900001))


def test_production_authenticated_read_fails_closed() -> None:
    """With the default (Unavailable) read-auth port, authenticated reads refuse."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_load("account_snapshot.json"))

    gw = _gateway(handler, read_auth=UnavailableReadAuthPort())
    with pytest.raises(ReadAuthUnavailable):
        asyncio.run(gw.get_account_snapshot(account_index=900001))
