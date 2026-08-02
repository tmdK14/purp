"""Plan 6 — PrivyHttpClient unit tests (offline, httpx.MockTransport).

No live Privy credentials are used; every HTTP call is served by an in-process
``httpx.MockTransport`` fake.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.signer.privy.client import (
    DEFAULT_BASE_URL,
    PrivyHttpClient,
    PrivyUnavailable,
    UnavailablePrivyClient,
    client_from_env,
)

APP_ID = "app-test-123"
APP_SECRET = "SUPER_SECRET_APP_SECRET_VALUE"  # distinctive: must never leak
SIGNATURE = "0x" + "11" * 65  # r32|s32|v1 == 65 bytes


def _wallet_auth_key() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return "wallet-auth:" + base64.b64encode(der).decode("ascii")


AUTH_KEY = _wallet_auth_key()


def _client(handler) -> PrivyHttpClient:
    return PrivyHttpClient(
        app_id=APP_ID,
        app_secret=APP_SECRET,
        authorization_private_key=AUTH_KEY,
        authorization_key_id="key-1",
        base_url=DEFAULT_BASE_URL,
        transport=httpx.MockTransport(handler),
    )


def test_create_wallet_happy_path_returns_id_and_address():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "wlt_abc",
                "address": "0xdeadbeef",
                "chain_type": "ethereum",
                "policy_ids": [],
                "additional_signers": [],
                "owner_id": None,
                "created_at": 1,
            },
        )

    wallet = _client(handler).create_wallet()
    assert wallet.id == "wlt_abc"
    assert wallet.address == "0xdeadbeef"
    assert wallet.chain_type == "ethereum"
    assert captured["request"].url.path == "/v1/wallets"
    assert captured["body"] == {"chain_type": "ethereum"}


def test_get_wallet_happy_path():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/wallets/wlt_xyz"
        return httpx.Response(
            200, json={"id": "wlt_xyz", "address": "0xabc", "chain_type": "ethereum"}
        )

    wallet = _client(handler).get_wallet("wlt_xyz")
    assert wallet.id == "wlt_xyz"
    assert wallet.address == "0xabc"


@pytest.mark.parametrize("raw_hash", ["a" * 64, "0X" + "A" * 64, "0x" + "a" * 64])
def test_sign_hash_happy_path_headers_body_and_prefix(raw_hash):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "method": "secp256k1_sign",
                "data": {"signature": SIGNATURE, "encoding": "hex"},
            },
        )

    out = _client(handler).sign_hash(
        wallet_id="wlt_1", hash_hex=raw_hash, environment="testnet"
    )
    assert out == SIGNATURE

    req = captured["request"]
    # correct rpc endpoint
    assert req.url.path == "/v1/wallets/wlt_1/rpc"
    # HTTP Basic auth header + privy-app-id header + authorization signature
    auth = req.headers["authorization"]
    assert auth.startswith("Basic ")
    expected_basic = "Basic " + base64.b64encode(
        f"{APP_ID}:{APP_SECRET}".encode()
    ).decode()
    assert auth == expected_basic
    assert req.headers["privy-app-id"] == APP_ID
    assert req.headers["privy-authorization-signature"]
    # hash is sent 0x-prefixed + lowercased, regardless of input prefix/case
    assert captured["body"] == {
        "method": "secp256k1_sign",
        "params": {"hash": "0x" + "a" * 64},
    }


def test_non_2xx_raises_privy_unavailable_without_secret():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": "invalid_request", "message": "bad"})

    with pytest.raises(PrivyUnavailable) as exc:
        _client(handler).sign_hash(
            wallet_id="wlt_1", hash_hex="a" * 64, environment="testnet"
        )
    message = str(exc.value)
    assert "400" in message
    assert "invalid_request" in message
    # No secret material anywhere in the raised message.
    assert APP_SECRET not in message
    assert AUTH_KEY not in message
    assert AUTH_KEY.split("wallet-auth:")[1] not in message


def test_client_exposes_no_funds_movement_or_export_methods():
    client = _client(lambda r: httpx.Response(200, json={}))
    for forbidden in ("export", "transfer", "withdraw", "export_key"):
        assert not hasattr(client, forbidden)
        assert not hasattr(PrivyHttpClient, forbidden)


def test_client_from_env_unavailable_when_privy_vars_unset(monkeypatch):
    for var in (
        "PRIVY_APP_ID",
        "PRIVY_APP_SECRET",
        "PRIVY_AUTHORIZATION_PRIVATE_KEY",
        "PRIVY_AUTHORIZATION_KEY_ID",
        "PRIVY_WEBHOOK_SECRET",
    ):
        monkeypatch.delenv(var, raising=False)
    client = client_from_env()
    assert isinstance(client, UnavailablePrivyClient)
    assert client.is_available() is False
    with pytest.raises(PrivyUnavailable):
        client.sign_hash(wallet_id="w", hash_hex="a" * 64, environment="testnet")
