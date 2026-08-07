"""Plan 7 — mainnet read-only adapter: labelling, retries, no testnet fallback.

httpx.MockTransport, no network. Follows the repo's asyncio.run convention.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.venues.lighter import mainnet_facts as facts
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.errors import (
    LighterMalformedResponse,
    LighterTemporaryOutage,
)
from app.venues.lighter.mainnet_adapter import (
    MainnetReadAdapter,
    RetryPolicy,
    build_mainnet_read_adapter,
)

MAINNET = facts.MAINNET_API_URL


def _adapter(handler, *, retry=None, sleep=None) -> MainnetReadAdapter:
    client = LighterReadClient(
        base_url=MAINNET, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return MainnetReadAdapter(
        client=client, base_url=MAINNET,
        retry=retry or RetryPolicy(attempts=3, base_delay_s=0.0, jitter_s=0.0),
        sleep=sleep or _noop_sleep(),
    )


def _noop_sleep():
    async def _sleep(_delay):
        return None
    return _sleep


# --- no testnet fallback -----------------------------------------------------

@pytest.mark.parametrize("bad", [
    "https://api.rh-testnet.lighter.xyz",
    "https://api.testnet.example",
    "https://staging.example",
])
def test_adapter_rejects_non_mainnet_base_url(bad):
    client = LighterReadClient(base_url=bad, http=httpx.AsyncClient())
    with pytest.raises(ValueError):
        MainnetReadAdapter(client=client, base_url=bad)


def test_factory_fail_closed_outside_production():
    class S:
        environment = "staging"
        lighter_environment = "testnet"
        mainnet_api_url = MAINNET
    with pytest.raises(RuntimeError, match="fail closed"):
        build_mainnet_read_adapter(S(), httpx.AsyncClient())


# --- env-labelled responses + parsing ----------------------------------------

def test_market_list_is_production_labelled_and_parsed():
    def handler(req):
        assert req.url.path == "/api/v1/orderBooks"
        return httpx.Response(200, json={"code": 200, "order_books": [
            {"symbol": "PLTR", "market_id": 34}]})
    out = asyncio.run(_adapter(handler).market_list())
    assert out.environment == "PRODUCTION"
    assert out.signing_domain_chain_id == 466324
    assert out.retrieved_at.endswith("+00:00")
    assert out.data == [{"symbol": "PLTR", "market_id": 34}]


def test_exchange_metadata_uses_info_without_api_prefix():
    seen = {}
    def handler(req):
        seen["path"] = req.url.path
        return httpx.Response(200, json={"contract_address": facts.INFO_CONTRACT_ADDRESS})
    out = asyncio.run(_adapter(handler).exchange_metadata())
    assert seen["path"] == "/info"  # NOT /api/v1/info
    assert out.data["contract_address"] == facts.INFO_CONTRACT_ADDRESS


def test_funding_uses_hyphenated_route():
    seen = {}
    def handler(req):
        seen["path"] = req.url.path
        return httpx.Response(200, json={"code": 200, "funding_rates": [{"market_id": 0}]})
    out = asyncio.run(_adapter(handler).funding_rates())
    assert seen["path"] == "/api/v1/funding-rates"
    assert out.data == [{"market_id": 0}]


def test_balances_and_positions_from_account_object():
    account = {"code": 200, "accounts": [{
        "collateral": "1000.00", "available_balance": "900.00",
        "positions": [{"market_id": 1, "symbol": "BTC"}]}]}
    def handler(req):
        return httpx.Response(200, json=account)
    bal = asyncio.run(_adapter(handler).balances(account_index=5))
    assert bal.data["collateral"] == "1000.00"
    assert bal.data["collateral_asset"] == "USDG"  # not USDC
    pos = asyncio.run(_adapter(handler).positions(account_index=5))
    assert pos.data == [{"market_id": 1, "symbol": "BTC"}]


# --- bounded retries + jitter ------------------------------------------------

def test_temporary_outage_retried_then_succeeds():
    calls = {"n": 0}
    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json={"code": 200, "order_books": []})
    delays = []
    async def sleep(d):
        delays.append(d)
    out = asyncio.run(_adapter(handler, sleep=sleep).market_list())
    assert calls["n"] == 3           # 2 failures + 1 success
    assert len(delays) == 2          # slept between the 2 retries
    assert out.environment == "PRODUCTION"


def test_retry_exhaustion_raises_last_error():
    def handler(req):
        return httpx.Response(503)
    with pytest.raises(LighterTemporaryOutage):
        asyncio.run(_adapter(handler).market_list())


def test_rate_limited_respects_retry_after():
    calls = {"n": 0}
    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"})
        return httpx.Response(200, json={"code": 200, "order_books": []})
    delays = []
    async def sleep(d):
        delays.append(d)
    asyncio.run(_adapter(handler, sleep=sleep).market_list())
    assert calls["n"] == 2
    assert delays == [0.05]  # honored the server's Retry-After


def test_malformed_response_not_retried():
    calls = {"n": 0}
    def handler(req):
        calls["n"] += 1
        return httpx.Response(200, content=b"not json", headers={"content-type": "text/plain"})
    with pytest.raises(LighterMalformedResponse):
        asyncio.run(_adapter(handler).market_list())
    assert calls["n"] == 1  # deterministic error, single attempt


def test_no_mutation_methods_exposed():
    names = set(dir(MainnetReadAdapter))
    for forbidden in ("submit", "send_tx", "sendTx", "place_order", "deposit",
                      "withdraw", "transfer", "sign", "cancel_order"):
        assert forbidden not in names
