"""purp-lighter-signer /v1/auth-token fail-closed contract tests.

The emergency controller cannot mint a Lighter READ auth token itself (it holds no
API private key), so this isolated signer mints a short-lived token via the official
``SignerClient.create_auth_token_with_expiry`` — reusing the SAME fail-closed gates as
``/v1/change-pub-key-payload`` (auth / fence / env-armed / signing-key resolvable) and
the SAME public-only secret-hygiene audit on the outgoing body. Nothing is submitted
to the venue.

The gate tests run OFFLINE (no SDK). The happy path (when the native SDK is present)
mints a token from a LOCALLY generated throwaway key and proves the response carries
ONLY the public contract — no private key material, and the token never appears in a
log line.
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

ACCT = 42
KEY = 0


def _body(account_index=ACCT, api_key_index=KEY, deadline_seconds=None):
    b = {"account_index": account_index, "api_key_index": api_key_index}
    if deadline_seconds is not None:
        b["deadline_seconds"] = deadline_seconds
    return b


@pytest.fixture(autouse=True)
def _reset_env(monkeypatch):
    for var in (
        "PURP_LIGHTER_FENCED_ACCOUNT_INDEX",
        "PURP_LIGHTER_FENCED_API_KEY_INDEX",
        "PURP_LIGHTER_FENCED_MARKET_INDEX",
        "PURP_LIGHTER_ENVIRONMENT",
        "PURP_LIGHTER_MAINNET_ENABLED",
        "PURP_SIGNER_DURABLE_CUSTODY",
        "PURP_SIGNER_CUSTODY_DIR",
        "PURP_SIGNER_MASTER_KEK",
        "LIGHTER_API_PRIVATE_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    yield


def _sdk_available() -> bool:
    try:
        from lighter.endpoint_profiles import ROBINHOOD_TESTNET  # noqa: F401
        from lighter.signer_client import SignerClient, create_api_key  # noqa: F401

        return True
    except Exception:
        return False


sdk = pytest.mark.skipif(
    not _sdk_available(), reason="official lighter-sdk (with native signer) not installed"
)


# --------------------------------------------------------------------------- #
# Deadline clamping (pure unit).
# --------------------------------------------------------------------------- #
def test_clamp_deadline_defaults_and_ceiling():
    assert main._clamp_auth_deadline(None) == main._DEFAULT_AUTH_DEADLINE_SECONDS
    assert main._clamp_auth_deadline(0) == main._DEFAULT_AUTH_DEADLINE_SECONDS
    assert main._clamp_auth_deadline(-5) == main._DEFAULT_AUTH_DEADLINE_SECONDS
    assert main._clamp_auth_deadline(120) == 120
    assert main._clamp_auth_deadline(10_000) == main._MAX_AUTH_DEADLINE_SECONDS


# --------------------------------------------------------------------------- #
# Gate 1: auth (401) — runs BEFORE any fence/env check.
# --------------------------------------------------------------------------- #
def test_missing_token_rejected():
    assert c.post("/v1/auth-token", json=_body()).status_code == 401


def test_wrong_token_rejected():
    resp = c.post("/v1/auth-token", json=_body(), headers={"x-internal-token": "nope"})
    assert resp.status_code == 401


def test_auth_precedes_fence(monkeypatch):
    # A mismatched fence AND a missing token still yields 401 (auth is checked first).
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCT))
    resp = c.post("/v1/auth-token", json=_body(account_index=ACCT + 1))
    assert resp.status_code == 401


# --------------------------------------------------------------------------- #
# Gate 2: index fencing (403) — before any key is materialized.
# --------------------------------------------------------------------------- #
def test_fenced_account_mismatch_rejected(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCT))
    resp = c.post("/v1/auth-token", json=_body(account_index=ACCT + 1), headers=TOK)
    assert resp.status_code == 403


def test_fenced_api_key_mismatch_rejected(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", str(KEY))
    resp = c.post("/v1/auth-token", json=_body(api_key_index=KEY + 1), headers=TOK)
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Gate 3: environment binding armed (503) — unarmed mainnet is refused.
# --------------------------------------------------------------------------- #
def test_unarmed_mainnet_refused(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    resp = c.post("/v1/auth-token", json=_body(), headers=TOK)
    assert resp.status_code == 503
    assert resp.json()["detail"] == main.ENVIRONMENT_BINDING_UNARMED


# --------------------------------------------------------------------------- #
# Gate 4: signing key resolvable (503) — testnet armed but no key for the slot.
# --------------------------------------------------------------------------- #
def test_no_signing_key_refused(monkeypatch):
    # Testnet is armed by default; no env key and no durable custody -> 503.
    resp = c.post("/v1/auth-token", json=_body(), headers=TOK)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "no api key configured"


# --------------------------------------------------------------------------- #
# Happy path (native SDK present): mints a token from a LOCAL key and returns ONLY
# the public contract — no private key material, token never logged, nothing submitted.
# --------------------------------------------------------------------------- #
@sdk
def test_mints_token_public_only_no_key_material(monkeypatch, caplog):
    from lighter.signer_client import create_api_key

    priv, _pub, err = create_api_key()
    assert not err and priv

    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", priv)
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCT))
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", str(KEY))

    with caplog.at_level("DEBUG"):
        resp = c.post("/v1/auth-token", json=_body(deadline_seconds=120), headers=TOK)
    assert resp.status_code == 200, resp.text
    j = resp.json()

    # Exact public-only response contract.
    assert set(j) == {"auth_token", "expires_at_ms", "account_index", "api_key_index"}
    assert isinstance(j["auth_token"], str) and j["auth_token"]
    assert j["account_index"] == ACCT
    assert j["api_key_index"] == KEY
    # expires_at_ms reflects the requested (clamped) deadline, in the future.
    import time as _t

    now_ms = int(_t.time() * 1000)
    assert now_ms < j["expires_at_ms"] <= now_ms + 121_000

    # The private key NEVER appears in the response body or logs; the minted token
    # (a read credential) is never logged either; no forbidden field name is present.
    assert priv not in resp.text
    assert priv not in caplog.text
    assert j["auth_token"] not in caplog.text
    for token in ("private", "secret", "seed", "mnemonic", "privkey", "export"):
        assert token not in {k.lower() for k in j}


@sdk
def test_deadline_is_clamped_to_ceiling(monkeypatch):
    from lighter.signer_client import create_api_key

    priv, _pub, err = create_api_key()
    assert not err and priv
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", priv)
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCT))
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", str(KEY))

    import time as _t

    now_ms = int(_t.time() * 1000)
    resp = c.post("/v1/auth-token", json=_body(deadline_seconds=99_999), headers=TOK)
    assert resp.status_code == 200, resp.text
    ceiling_ms = now_ms + (main._MAX_AUTH_DEADLINE_SECONDS + 2) * 1000
    assert resp.json()["expires_at_ms"] <= ceiling_ms
