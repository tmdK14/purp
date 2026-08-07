"""Unit tests for the Privy token verifier (app/services/privy.py).

Rules encode the REAL Task 0 spike findings: access tokens carry `sid` and no
`linked_accounts`; identity tokens carry `linked_accounts` (snake_case
`chain_type`) and no `sid`, plus tolerated extras like `cr`.
"""
from __future__ import annotations

import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import SecretStr

from app.config import settings
from app.services import privy

APP_ID = "app-123"


@pytest.fixture(autouse=True)
def _privy_settings(privy_keys, monkeypatch):
    """Module-local (does not touch the wider suite): point the verifier at the
    test keypair + app id + a 300s identity max age."""
    _, public_pem = privy_keys
    monkeypatch.setattr(settings, "privy_app_id", APP_ID, raising=False)
    monkeypatch.setattr(settings, "privy_verification_key", SecretStr(public_pem), raising=False)
    monkeypatch.setattr(settings, "privy_identity_max_age_seconds", 300, raising=False)


def _other_private_pem() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _identity_extra(accounts=None, **more):
    la = json.dumps(accounts if accounts is not None else [
        {"type": "wallet", "chain_type": "ethereum",
         "address": "0xAbc0000000000000000000000000000000000001"},
    ])
    extra = {"linked_accounts": la}
    extra.update(more)
    return extra


# --- happy paths -----------------------------------------------------------

def test_valid_access_token(make_token):
    claims = privy.verify_access_token(make_token())
    assert claims["sub"] == "did:privy:abc" and claims["sid"] == "sid-abc"


def test_valid_identity_token_without_sid(make_token):
    claims = privy.verify_identity_token(make_token(sid=None, extra=_identity_extra()))
    assert "linked_accounts" in claims and "sid" not in claims


def test_identity_token_accepts_observed_cr_claim(make_token):
    claims = privy.verify_identity_token(
        make_token(sid=None, extra=_identity_extra(cr="observed-extra-claim"))
    )
    assert claims["cr"] == "observed-extra-claim"


# --- access-token role rules ----------------------------------------------

def test_access_token_requires_sid(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(sid=None))
    assert ei.value.reason == privy.REASON_ACCESS_MISSING_SID


def test_access_token_with_linked_accounts_rejected(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(extra=_identity_extra()))
    assert ei.value.reason == privy.REASON_ACCESS_ROLE


def test_identity_presented_as_access_fails(make_token):
    idt = make_token(sid=None, extra=_identity_extra())
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(idt)
    assert ei.value.reason == privy.REASON_ACCESS_ROLE


def test_access_presented_as_identity_fails(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_identity_token(make_token())  # no linked_accounts
    assert ei.value.reason == privy.REASON_IDENTITY_ROLE


# --- shared claim validation ----------------------------------------------

def test_rejects_non_es256(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(alg="HS256", key="shared-secret"))


def test_rejects_bad_signature(make_token):
    forged = make_token(key=_other_private_pem())  # signed by a different key
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(forged)


def test_rejects_wrong_issuer(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(iss="evil.io"))


def test_rejects_wrong_audience(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(aud="some-other-app"))


def test_rejects_expired(make_token):
    # expired beyond the 30s clock-skew allowance
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(exp=int(time.time()) - 120))


def test_rejects_future_iat(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(iat=int(time.time()) + 9999))


def test_rejects_missing_sub(make_token):
    with pytest.raises(privy.PrivyAuthError):
        privy.verify_access_token(make_token(sub=None))


def test_rejects_empty_sub(make_token):
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(make_token(sub=""))
    assert ei.value.reason == privy.REASON_INVALID_SUB


def test_rejects_stale_identity_token(make_token):
    stale = make_token(sid=None, iat=int(time.time()) - 1000, extra=_identity_extra())
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_identity_token(stale)
    assert ei.value.reason == privy.REASON_IDENTITY_STALE


# --- linked_accounts structural validation --------------------------------

def test_linked_accounts_must_be_a_string():
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": [{"type": "wallet"}]})  # already a list
    assert ei.value.reason == privy.REASON_LINKED_ACCOUNTS


def test_linked_accounts_malformed_json():
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": "{not json"})
    assert ei.value.reason == privy.REASON_LINKED_ACCOUNTS


def test_linked_accounts_non_array():
    with pytest.raises(privy.PrivyAuthError):
        privy.ethereum_linked_wallets({"linked_accounts": json.dumps({"not": "a list"})})


def test_linked_accounts_non_object_entry():
    la = json.dumps(["a-string", {"type": "wallet", "chain_type": "ethereum",
                                  "address": "0xAbc0000000000000000000000000000000000002"}])
    with pytest.raises(privy.PrivyAuthError):
        privy.ethereum_linked_wallets({"linked_accounts": la})


# --- ethereum wallet extraction -------------------------------------------

def test_extracts_snake_case_ethereum_and_normalizes():
    la = json.dumps([
        {"type": "wallet", "chain_type": "ethereum",
         "address": "0xAbC0000000000000000000000000000000000001"},  # mixed case
    ])
    assert privy.ethereum_linked_wallets({"linked_accounts": la}) == {
        "0xabc0000000000000000000000000000000000001"
    }


def test_ignores_email_solana_and_other_entries():
    la = json.dumps([
        {"type": "wallet", "chain_type": "ethereum",
         "address": "0xAbc0000000000000000000000000000000000003"},
        {"type": "wallet", "chain_type": "solana", "address": "So1anaAddr"},
        {"type": "email", "address": "user@example.com"},
        {"type": "google_oauth", "subject": "google-123"},
    ])
    assert privy.ethereum_linked_wallets({"linked_accounts": la}) == {
        "0xabc0000000000000000000000000000000000003"
    }


# Fail-closed contract: a claimed Ethereum wallet with a bad address must RAISE,
# not be silently skipped (malformed data must not masquerade as an absent wallet).

def test_ethereum_entry_missing_address_fails_closed():
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum"}])  # no address key
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": la})
    assert ei.value.reason == privy.REASON_LINKED_ACCOUNTS


def test_ethereum_entry_non_string_address_fails_closed():
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": None}])
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": la})
    assert ei.value.reason == privy.REASON_LINKED_ACCOUNTS


@pytest.mark.parametrize("bad_address", ["0xnothexnothexnothexnothexnothexnothexnoth",
                                         "0xABC", "abc", "0x" + "a" * 41, ""])
def test_ethereum_entry_malformed_address_fails_closed(bad_address):
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum", "address": bad_address}])
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": la})
    assert ei.value.reason == privy.REASON_LINKED_ACCOUNTS


def test_valid_ethereum_before_malformed_still_fails_closed():
    # a good wallet followed by a malformed Ethereum wallet must still fail closed
    la = json.dumps([
        {"type": "wallet", "chain_type": "ethereum",
         "address": "0xAbc0000000000000000000000000000000000004"},
        {"type": "wallet", "chain_type": "ethereum", "address": "0xBAD"},
    ])
    with pytest.raises(privy.PrivyAuthError):
        privy.ethereum_linked_wallets({"linked_accounts": la})


def test_malformed_ethereum_entry_error_leaks_no_address_or_account():
    secret_address = "0xdeadbeefSECRETADDRESSdeadbeefdeadbe"  # malformed + secret-looking
    la = json.dumps([{"type": "wallet", "chain_type": "ethereum",
                      "address": secret_address, "note": "SECRET-ACCOUNT-DATA"}])
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.ethereum_linked_wallets({"linked_accounts": la})
    err = ei.value
    surface = " ".join([str(err), repr(err), err.reason, repr(getattr(err, "args", ()))])
    assert secret_address not in surface
    assert "SECRET-ACCOUNT-DATA" not in surface
    assert str(err) == "privy token verification failed"
    assert err.reason == privy.REASON_LINKED_ACCOUNTS


# --- secret hygiene --------------------------------------------------------

def test_error_is_generic_and_leaks_no_secrets(make_token):
    secret_sub = "did:privy:SECRET-DID-DO-NOT-LEAK"
    secret_sid = "SECRET-SID-DO-NOT-LEAK"
    forged = make_token(sub=secret_sub, sid=secret_sid, key=_other_private_pem())  # bad signature
    with pytest.raises(privy.PrivyAuthError) as ei:
        privy.verify_access_token(forged)
    err = ei.value
    surface = " ".join([str(err), repr(err), err.reason, repr(getattr(err, "args", ()))])
    for needle in (forged, secret_sub, secret_sid):
        assert needle not in surface
    # message is always the fixed generic string; reason is a fixed sanitized code
    assert str(err) == "privy token verification failed"
    assert err.reason in privy._ALLOWED_REASONS
    # no PyJWT class/text leaks into the chain the caller can see
    assert err.__cause__ is None
