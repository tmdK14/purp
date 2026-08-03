"""Unit tests for the Privy ES256 token verifier (app/services/privy.py).

Uses a fresh ES256 keypair (privy_keys) + a JWT factory (make_token) from
conftest. No real Privy keys/tokens. Covers signature/alg/iss/aud/exp/iat, the
access-vs-identity role split, iat freshness, and linked-account extraction
(fail-closed). Every failure must be a generic PrivyAuthError with a fixed reason.
"""
from __future__ import annotations

import json
import time

import pytest
from pydantic import SecretStr

from app.config import settings
from app.services import privy


@pytest.fixture(autouse=True)
def _cfg(privy_keys, monkeypatch):
    _, public_pem = privy_keys
    monkeypatch.setattr(settings, "privy_app_id", "app-123", raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", SecretStr(public_pem), raising=False)
    monkeypatch.setattr(settings, "privy_identity_max_age_seconds", 300, raising=False)


def _identity_extra(address="0x" + "a" * 40, chain_type="ethereum", cr=None):
    la = json.dumps([{"type": "wallet", "chain_type": chain_type, "address": address}])
    extra = {"linked_accounts": la}
    if cr is not None:
        extra["cr"] = cr
    return extra


# ---------------- access token ----------------

def test_valid_access_token(make_token):
    claims = privy.verify_access_token(make_token())
    assert claims["sub"] == "did:privy:abc" and claims["sid"] == "sid-abc"


def test_access_requires_sid(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(sid=None))
    assert ei.value.reason == privy.REASON_ACCESS_MISSING_SID


def test_access_with_linked_accounts_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(extra=_identity_extra()))
    assert ei.value.reason == privy.REASON_ACCESS_ROLE


# ---------------- identity token ----------------

def test_valid_identity_token_without_sid(make_token):
    claims = privy.verify_identity_token(make_token(sid=None, extra=_identity_extra()))
    assert claims["sub"] == "did:privy:abc" and "linked_accounts" in claims


def test_identity_accepts_extra_cr_claim(make_token):
    claims = privy.verify_identity_token(make_token(sid=None, extra=_identity_extra(cr="x")))
    assert claims["cr"] == "x"


def test_identity_without_linked_accounts_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_identity_token(make_token(sid=None))
    assert ei.value.reason == privy.REASON_IDENTITY_ROLE


def test_identity_stale_iat_rejected(make_token):
    old = int(time.time()) - 10_000
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_identity_token(make_token(sid=None, iat=old, extra=_identity_extra()))
    assert ei.value.reason == privy.REASON_IDENTITY_STALE


# ---------------- shared claim validation ----------------

def test_wrong_issuer_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(iss="evil.example"))
    assert ei.value.reason == privy.REASON_INVALID_TOKEN


def test_wrong_audience_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(aud="someone-else"))
    assert ei.value.reason == privy.REASON_INVALID_TOKEN


def test_expired_token_rejected(make_token):
    now = int(time.time())
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(iat=now - 1000, exp=now - 500))


def test_future_iat_rejected(make_token):
    future = int(time.time()) + 10_000
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(iat=future, exp=future + 600))
    assert ei.value.reason == privy.REASON_INVALID_TOKEN


def test_missing_sub_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(sub=None))
    assert ei.value.reason in (privy.REASON_INVALID_SUB, privy.REASON_INVALID_TOKEN)


def test_wrong_algorithm_rejected(make_token):
    # HS256 with the PEM as an HMAC secret must be rejected (alg allow-list = ES256).
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(alg="HS256", key="x" * 40))
    assert ei.value.reason == privy.REASON_INVALID_TOKEN


def test_wrong_signing_key_rejected(make_token):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(key=other))
    assert ei.value.reason == privy.REASON_INVALID_TOKEN


def test_garbage_token_rejected():
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token("not-a-jwt")
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token("")


# ---------------- ethereum_linked_wallets (fail-closed) ----------------

def test_linked_wallets_extracts_normalized(make_token):
    claims = privy.verify_identity_token(
        make_token(sid=None, extra=_identity_extra(address="0x" + "Ab" * 20))
    )
    wallets = privy.ethereum_linked_wallets(claims)
    assert wallets == {("0x" + "ab" * 20)}


def test_linked_wallets_ignores_non_ethereum(make_token):
    la = json.dumps([
        {"type": "email", "address": "a@b.com"},
        {"type": "wallet", "chain_type": "solana", "address": "sol"},
        {"type": "wallet", "chain_type": "ethereum", "address": "0x" + "c" * 40},
    ])
    claims = privy.verify_identity_token(make_token(sid=None, extra={"linked_accounts": la}))
    assert privy.ethereum_linked_wallets(claims) == {"0x" + "c" * 40}


@pytest.mark.parametrize("bad", [
    123,                                              # not a string
    "{not json",                                      # invalid JSON
    json.dumps({"not": "a list"}),                    # not an array
    json.dumps(["not-a-dict"]),                        # non-object entry
    json.dumps([{"type": "wallet", "chain_type": "ethereum"}]),          # missing address
    json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": 5}]),  # non-string
    json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": "0xzz"}]),  # malformed
])
def test_linked_wallets_malformed_fail_closed(bad):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": bad})
    assert ei.value.reason == privy.REASON_LINKED_ACCOUNTS


def test_error_message_is_generic_and_reason_is_fixed(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(iss="evil.example"))
    assert str(ei.value) == "privy token verification failed"
    assert ei.value.reason in privy._ALLOWED_REASONS
