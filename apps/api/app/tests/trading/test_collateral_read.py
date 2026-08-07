"""Plan 6A §6 — read-only collateral / deposit reads + deposit-intent PREVIEW.

Offline: the EVM JSON-RPC probe and the Lighter read client are both driven by
``httpx.MockTransport`` — no network, no credentials, nothing executed. Balances and
allowance are parsed; the deposit-intent preview is proven to contain masked addresses
only (no full address, no secret), decimals 6, and the ZkLighter spender.
"""
from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx

from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.config import lighter_base_url
from app.venues.lighter.collateral_read import (
    USDG_DECIMALS,
    USDG_SYMBOL,
    USDG_TOKEN_ADDRESS,
    ZKLIGHTER_DEPOSIT_ADDRESS,
    HttpxEvmRpcProbe,
    LighterCollateralReads,
    build_deposit_intent_preview,
    mask_hex,
)

OWNER = "0xAABBccddEEff0011223344556677889900aabbcc"
_ZK_LOWER = ZKLIGHTER_DEPOSIT_ADDRESS.lower()[2:]  # 20-byte hex, no 0x

# 1 ETH in wei, 12.34 USDG (6 decimals), 50 USDG allowance (6 decimals).
_ONE_ETH_WEI = 10**18
_USDG_BALANCE = 12_340_000
_USDG_ALLOWANCE = 50_000_000


def _rpc_probe(assert_spender=False) -> HttpxEvmRpcProbe:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        method = payload["method"]
        if method == "eth_getBalance":
            return _ok({"result": hex(_ONE_ETH_WEI)})
        if method == "eth_call":
            data = payload["params"][0]["data"]
            if data.startswith("0x70a08231"):  # balanceOf(address)
                return _ok({"result": hex(_USDG_BALANCE)})
            if data.startswith("0xdd62ed3e"):  # allowance(address,address)
                if assert_spender:
                    # The spender word (2nd arg) must be the ZkLighter deposit contract.
                    assert _ZK_LOWER in data.lower()
                return _ok({"result": hex(_USDG_ALLOWANCE)})
        return httpx.Response(500, json={"error": "unexpected"})

    return HttpxEvmRpcProbe(
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        rpc_url="https://rpc.testnet.chain.robinhood.com",
    )


def _ok(body: dict) -> httpx.Response:
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, **body})


def _read_client(handler) -> LighterReadClient:
    return LighterReadClient(
        base_url=lighter_base_url("testnet"),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _reads(*, rpc=None, venue_handler=None) -> LighterCollateralReads:
    def default_venue(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"code": 404})

    return LighterCollateralReads(
        rpc=rpc or _rpc_probe(),
        read_client=_read_client(venue_handler or default_venue),
    )


# --------------------------------------------------------------------------- #
# On-chain (L1) reads
# --------------------------------------------------------------------------- #
def test_native_eth_gas_balance_parsed():
    reads = _reads()
    assert asyncio.run(reads.native_eth_gas_balance(OWNER)) == _ONE_ETH_WEI


def test_usdg_wallet_balance_parsed():
    reads = _reads()
    assert asyncio.run(reads.usdg_wallet_balance(OWNER)) == _USDG_BALANCE


def test_usdg_allowance_parsed_and_spender_is_zklighter():
    reads = _reads(rpc=_rpc_probe(assert_spender=True))
    allowance = asyncio.run(reads.usdg_allowance(OWNER))
    assert allowance == _USDG_ALLOWANCE  # spender assertion inside the mock handler


# --------------------------------------------------------------------------- #
# Venue reads
# --------------------------------------------------------------------------- #
def test_lighter_account_collateral_parsed():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/account")
        return httpx.Response(
            200,
            json={"code": 200, "accounts": [{"account_index": 900001, "collateral": "1025.400000"}]},
        )

    reads = _reads(venue_handler=handler)
    col = asyncio.run(reads.lighter_account_collateral(900001))
    assert col == Decimal("1025.400000")


def test_latest_deposit_status_and_step():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/deposit/latest")
        return httpx.Response(
            200,
            json={
                "code": 200,
                "deposit": {
                    "status": "CONFIRMED",
                    "step": "credited",
                    "amount": "100.000000",
                    "tx_hash": "0x" + "ab" * 32,
                },
            },
        )

    reads = _reads(venue_handler=handler)
    dep = asyncio.run(reads.latest_deposit(900001))
    assert dep.status == "CONFIRMED"
    assert dep.step == "credited"
    # tx hash is masked, never full.
    assert dep.tx_hash_masked == mask_hex("0x" + "ab" * 32)
    assert ("0x" + "ab" * 32) != dep.tx_hash_masked


def test_registered_api_key_slots_parsed():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/apikeys")
        return httpx.Response(
            200,
            json={
                "code": 200,
                "api_keys": [
                    {"api_key_index": 0, "public_key": "0xPUB0"},
                    {"api_key_index": 2, "public_key": "0xPUB2"},
                ],
            },
        )

    reads = _reads(venue_handler=handler)
    slots = asyncio.run(reads.registered_api_key_slots(900001))
    assert [(s.api_key_index, s.public_key) for s in slots] == [(0, "0xPUB0"), (2, "0xPUB2")]


def test_registered_api_key_slots_absent_is_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 21109, "message": "no api key"})

    reads = _reads(venue_handler=handler)
    assert asyncio.run(reads.registered_api_key_slots(900001)) == []


# --------------------------------------------------------------------------- #
# Deposit-intent PREVIEW (sanitized; no execution)
# --------------------------------------------------------------------------- #
def test_deposit_intent_preview_masked_only_no_secret():
    preview = build_deposit_intent_preview(
        environment="testnet",
        amount="12.34",
        owner_account=OWNER,
        lighter_account_index=900001,
    )
    # Correct public facts.
    assert preview["token_symbol"] == USDG_SYMBOL
    assert preview["decimals"] == USDG_DECIMALS == 6
    assert preview["lighter_account_index"] == 900001
    assert preview["amount"] == "12.34"

    # Allowance target == ZkLighter deposit contract (masked, same as deposit contract).
    assert preview["expected_allowance_target_masked"] == mask_hex(ZKLIGHTER_DEPOSIT_ADDRESS)
    assert preview["deposit_contract_masked"] == mask_hex(ZKLIGHTER_DEPOSIT_ADDRESS)
    assert preview["token_address_masked"] == mask_hex(USDG_TOKEN_ADDRESS)
    assert preview["owner_account_masked"] == mask_hex(OWNER)

    blob = json.dumps(preview)
    # No FULL address and no secret material may appear.
    for full in (USDG_TOKEN_ADDRESS, ZKLIGHTER_DEPOSIT_ADDRESS, OWNER):
        assert full not in blob
    for secret in ("private", "secret", "mnemonic", "seed", "privkey"):
        assert secret not in blob.lower()
    # No calldata / execution artifacts.
    assert "calldata" not in blob.lower()


def test_deposit_intent_preview_is_testnet_only():
    import pytest

    with pytest.raises(ValueError):
        build_deposit_intent_preview(
            environment="mainnet",
            amount="1",
            owner_account=OWNER,
            lighter_account_index=1,
        )
