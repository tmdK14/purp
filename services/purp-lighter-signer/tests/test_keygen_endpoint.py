"""purp-lighter-signer /v1/generate-api-key fail-closed contract tests (Plan 6A).

Mirrors test_service.py: FastAPI TestClient, internal-token auth, and the SDK
keygen seam (``app.main._sdk_generate_keypair``) monkeypatched so no native SDK is
invoked. The single, load-bearing invariant asserted throughout: the freshly
generated PRIVATE key never appears in the response body or the logs.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}

# A recognizable private key the SDK seam "generates"; it must never escape.
FAKE_PRIVATE = "0xPRIVATE-KEYGEN-SEED-DO-NOT-LEAK-deadbeef"
FAKE_PUBLIC = "0xPUBLIC-035de46c44b0000000000000000000000000"

_acct = [1000]


def _fresh_account() -> int:
    """A distinct account_index per test so the process-global slot store never
    aliases across tests."""
    _acct[0] += 1
    return _acct[0]


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    """Clear the per-process slot stores and unset any fence env before each test."""
    main._GENERATED_KEYS.clear()
    main._GENERATED_PRIVATE_KEYS.clear()
    for var in (
        "PURP_LIGHTER_FENCED_ACCOUNT_INDEX",
        "PURP_LIGHTER_FENCED_API_KEY_INDEX",
        "PURP_LIGHTER_FENCED_MARKET_INDEX",
    ):
        monkeypatch.delenv(var, raising=False)
    yield
    main._GENERATED_KEYS.clear()
    main._GENERATED_PRIVATE_KEYS.clear()


def _patch_keygen(monkeypatch, private=FAKE_PRIVATE, public=FAKE_PUBLIC):
    monkeypatch.setattr(main, "_sdk_generate_keypair", lambda: (private, public))


def _body(account_index, api_key_index=0):
    return {"account_index": account_index, "api_key_index": api_key_index}


# --------------------------------------------------------------------------- #
# Auth
# --------------------------------------------------------------------------- #
def test_missing_token_rejected(monkeypatch):
    _patch_keygen(monkeypatch)
    assert c.post("/v1/generate-api-key", json=_body(_fresh_account())).status_code == 401


def test_wrong_token_rejected(monkeypatch):
    _patch_keygen(monkeypatch)
    resp = c.post(
        "/v1/generate-api-key",
        json=_body(_fresh_account()),
        headers={"x-internal-token": "wrong"},
    )
    assert resp.status_code == 401


# --------------------------------------------------------------------------- #
# Happy path + secret hygiene
# --------------------------------------------------------------------------- #
def test_generate_returns_public_only(monkeypatch):
    _patch_keygen(monkeypatch)
    acct = _fresh_account()
    resp = c.post("/v1/generate-api-key", json=_body(acct), headers=TOK)
    assert resp.status_code == 200
    j = resp.json()
    assert j["created"] is True
    assert j["public_key"] == FAKE_PUBLIC
    assert j["account_index"] == acct
    assert j["api_key_index"] == 0
    assert j["service"] == main.SERVICE_ID
    # Fingerprint is the documented sha256(public)[:16].
    import hashlib

    assert j["fingerprint"] == hashlib.sha256(FAKE_PUBLIC.encode()).hexdigest()[:16]
    # The exact response fields — no extras that could smuggle a secret.
    assert set(j) == {
        "account_index",
        "api_key_index",
        "public_key",
        "fingerprint",
        "created",
        "service",
    }
    # The private key never appears in the serialized response, nor any
    # forbidden field name.
    assert FAKE_PRIVATE not in resp.text
    for token in ("private", "secret", "seed", "mnemonic", "privkey", "export"):
        assert token not in {k.lower() for k in j}
    # ...but the signer DID retain the private key internally (opaque store).
    assert main._GENERATED_PRIVATE_KEYS[(acct, 0)] == FAKE_PRIVATE


def test_idempotent_second_call_does_not_regenerate(monkeypatch):
    acct = _fresh_account()
    calls = {"n": 0}

    def _keygen():
        calls["n"] += 1
        return (FAKE_PRIVATE, f"{FAKE_PUBLIC}-{calls['n']}")

    monkeypatch.setattr(main, "_sdk_generate_keypair", _keygen)

    first = c.post("/v1/generate-api-key", json=_body(acct), headers=TOK).json()
    second = c.post("/v1/generate-api-key", json=_body(acct), headers=TOK).json()

    assert first["created"] is True
    assert second["created"] is False
    # Same public material replayed; the SDK seam was invoked exactly once.
    assert second["public_key"] == first["public_key"]
    assert second["fingerprint"] == first["fingerprint"]
    assert calls["n"] == 1


# --------------------------------------------------------------------------- #
# Fencing
# --------------------------------------------------------------------------- #
def test_fenced_api_key_index_mismatch_rejected(monkeypatch):
    _patch_keygen(monkeypatch)
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", "3")
    resp = c.post(
        "/v1/generate-api-key",
        json=_body(_fresh_account(), api_key_index=4),  # K+1
        headers=TOK,
    )
    assert resp.status_code == 403


def test_fenced_account_index_mismatch_rejected(monkeypatch):
    _patch_keygen(monkeypatch)
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", "77")
    resp = c.post(
        "/v1/generate-api-key",
        json=_body(78, api_key_index=0),  # account != fenced 77
        headers=TOK,
    )
    assert resp.status_code == 403


def test_fenced_match_allowed(monkeypatch):
    _patch_keygen(monkeypatch)
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", "90")
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", "2")
    resp = c.post(
        "/v1/generate-api-key",
        json=_body(90, api_key_index=2),
        headers=TOK,
    )
    assert resp.status_code == 200
    assert resp.json()["created"] is True


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def test_negative_api_key_index_rejected(monkeypatch):
    _patch_keygen(monkeypatch)
    resp = c.post(
        "/v1/generate-api-key",
        json=_body(_fresh_account(), api_key_index=-1),
        headers=TOK,
    )
    assert resp.status_code == 400


# --------------------------------------------------------------------------- #
# Secret hygiene under logging
# --------------------------------------------------------------------------- #
def test_private_key_never_logged_or_returned(monkeypatch, caplog):
    known_private = "0xSUPER-SECRET-PRIVATE-KEY-0000000000000000"
    _patch_keygen(monkeypatch, private=known_private)
    acct = _fresh_account()
    with caplog.at_level("DEBUG"):
        resp = c.post("/v1/generate-api-key", json=_body(acct), headers=TOK)
    assert resp.status_code == 200
    # Never in the response body...
    assert known_private not in resp.text
    # ...and never in any emitted log record.
    assert known_private not in caplog.text
