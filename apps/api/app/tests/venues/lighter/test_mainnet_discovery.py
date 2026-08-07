"""Plan 7 Phase 2 — mainnet non-submitting account/api-key discovery."""
from __future__ import annotations

import asyncio

import httpx

from app.venues.lighter import mainnet_facts as facts
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.mainnet_adapter import MainnetReadAdapter, RetryPolicy
from app.venues.lighter.mainnet_discovery import (
    STATUS_AWAITING,
    STATUS_RESOLVED,
    MainnetDiscoveryService,
)

MAINNET = facts.MAINNET_API_URL


def _service(handler) -> MainnetDiscoveryService:
    client = LighterReadClient(
        base_url=MAINNET, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    adapter = MainnetReadAdapter(
        client=client, base_url=MAINNET,
        retry=RetryPolicy(attempts=1, base_delay_s=0.0, jitter_s=0.0),
    )
    return MainnetDiscoveryService(adapter=adapter)


def test_account_not_found_is_awaiting():
    def handler(req):
        return httpx.Response(200, json={"code": 21100, "message": "account not found"})
    out = asyncio.run(_service(handler).discover_account(l1_address="0xabc"))
    assert out.status == STATUS_AWAITING
    assert out.account_index is None
    assert out.sub_account_indices == ()
    assert out.environment == "mainnet"


def test_account_resolved_returns_lowest_index():
    def handler(req):
        return httpx.Response(200, json={"code": 200, "l1_address": "0xabc",
            "sub_accounts": [{"index": 551}, {"index": 12}]})
    out = asyncio.run(_service(handler).discover_account(l1_address="0xabc"))
    assert out.status == STATUS_RESOLVED
    assert out.account_index == 12
    assert out.sub_account_indices == (12, 551)


def test_empty_sub_accounts_is_awaiting():
    def handler(req):
        return httpx.Response(200, json={"code": 200, "sub_accounts": []})
    out = asyncio.run(_service(handler).discover_account(l1_address="0xabc"))
    assert out.status == STATUS_AWAITING


def test_api_key_slot_unregistered_when_not_found():
    def handler(req):
        return httpx.Response(200, json={"code": 21109, "message": "api key not found"})
    out = asyncio.run(_service(handler).api_key_slot(account_index=12, api_key_index=2))
    assert out.registered is False
    assert out.public_key is None


def test_api_key_slot_unregistered_for_zero_pubkey():
    def handler(req):
        return httpx.Response(200, json={"code": 200, "api_keys": [
            {"api_key_index": 2, "public_key": "0x0000000000000000000000000000000000000000000000000000000000000000"}]})
    out = asyncio.run(_service(handler).api_key_slot(account_index=12, api_key_index=2))
    assert out.registered is False


def test_api_key_slot_registered():
    def handler(req):
        return httpx.Response(200, json={"code": 200, "api_keys": [
            {"api_key_index": 2, "public_key": "0x8cbb00deadbeef01"}]})
    out = asyncio.run(_service(handler).api_key_slot(account_index=12, api_key_index=2))
    assert out.registered is True
    assert out.public_key == "0x8cbb00deadbeef01"


def test_discovery_refuses_testnet_adapter():
    # Fail-closed to mainnet is inherited from the adapter.
    import pytest
    client = LighterReadClient(base_url="https://api.rh-testnet.lighter.xyz",
                               http=httpx.AsyncClient())
    with pytest.raises(ValueError):
        MainnetReadAdapter(client=client, base_url="https://api.rh-testnet.lighter.xyz")
