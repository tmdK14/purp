"""purp-lighter-signer /v1/change-pub-key-payload fail-closed contract tests.

The api-key REGISTRATION payload MUST be built INSIDE this isolated signer, bound to
the signer's OWN custodied key — because the native ``SignChangePubKey`` signs the
transaction's L2 ``Sig`` with whatever key the FFI client is bound to. Building it with
a throwaway key (the diagnosed production bug) produces a tx the venue rejects with
``21120 invalid signature``.

These tests exercise the endpoint's fail-closed gates OFFLINE (auth / fence / env /
custody), and — when the native SDK is present — the happy path that binds a REAL
custodied key and returns ONLY the public payload (no private key ever escapes). The
endpoint never accepts a public key and never submits anything to the venue.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import custody  # noqa: E402
from app import main  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}

KEK = "66" * 32  # fixed 32-byte hex KEK; never a real value
ACCT = 1221
KEY = 2


def _body(account_index=ACCT, api_key_index=KEY, nonce=7, skip_nonce=0):
    return {
        "account_index": account_index,
        "api_key_index": api_key_index,
        "nonce": nonce,
        "skip_nonce": skip_nonce,
    }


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


def _arm_durable(monkeypatch, tmp_path, kek=KEK):
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path))
    monkeypatch.setenv("PURP_SIGNER_MASTER_KEK", kek)


def _sdk_available() -> bool:
    try:
        from lighter.endpoint_profiles import ROBINHOOD_TESTNET  # noqa: F401
        from lighter.signer_client import create_api_key, get_signer  # noqa: F401

        return True
    except Exception:
        return False


sdk = pytest.mark.skipif(
    not _sdk_available(), reason="official lighter-sdk (with native signer) not installed"
)


# --------------------------------------------------------------------------- #
# Gate 1: auth
# --------------------------------------------------------------------------- #
def test_missing_token_rejected():
    assert c.post("/v1/change-pub-key-payload", json=_body()).status_code == 401


def test_wrong_token_rejected():
    resp = c.post(
        "/v1/change-pub-key-payload",
        json=_body(),
        headers={"x-internal-token": "wrong"},
    )
    assert resp.status_code == 401


# --------------------------------------------------------------------------- #
# Gate 2: index fencing (before any key is materialized)
# --------------------------------------------------------------------------- #
def test_fenced_account_mismatch_rejected(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCT))
    resp = c.post(
        "/v1/change-pub-key-payload", json=_body(account_index=ACCT + 1), headers=TOK
    )
    assert resp.status_code == 403


def test_fenced_api_key_mismatch_rejected(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", str(KEY))
    resp = c.post(
        "/v1/change-pub-key-payload", json=_body(api_key_index=KEY + 1), headers=TOK
    )
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Gate 3: environment binding must be armed (unarmed mainnet is refused)
# --------------------------------------------------------------------------- #
def test_unarmed_mainnet_refused(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_ENVIRONMENT", "mainnet")
    # No PURP_LIGHTER_MAINNET_ENABLED -> binding not armed.
    resp = c.post("/v1/change-pub-key-payload", json=_body(), headers=TOK)
    assert resp.status_code == 503
    assert resp.json()["detail"] == main.ENVIRONMENT_BINDING_UNARMED


# --------------------------------------------------------------------------- #
# Gate 4: the OWN custodied key for the slot must exist
# --------------------------------------------------------------------------- #
def test_no_custody_key_for_slot_refused(monkeypatch):
    # Testnet is armed by default, but no durable custody key exists -> 503.
    resp = c.post("/v1/change-pub-key-payload", json=_body(), headers=TOK)
    assert resp.status_code == 503
    assert resp.json()["detail"] == "no custody key for slot"


def test_custody_key_for_other_slot_does_not_satisfy_gate(monkeypatch, tmp_path):
    _arm_durable(monkeypatch, tmp_path)
    store = custody.EnvelopeKeyStore(str(tmp_path), KEK)
    # Seed a key for a DIFFERENT slot; the requested slot is still unsatisfied.
    store.create(
        custody.Slot(account_index=ACCT, api_key_index=KEY),
        private_key="0xNOT-A-REAL-KEY-1111111111111111111111111111",
        public_key="0xPUBLIC-OTHER-SLOT-0000000000000000000000000",
    )
    resp = c.post(
        "/v1/change-pub-key-payload",
        json=_body(account_index=ACCT + 5),
        headers=TOK,
    )
    assert resp.status_code == 503
    assert resp.json()["detail"] == "no custody key for slot"


# --------------------------------------------------------------------------- #
# Happy path (native SDK present): binds the REAL custodied key and returns ONLY
# the public payload with an EMPTY L1Sig; no private key escapes.
# --------------------------------------------------------------------------- #
@sdk
def test_builds_payload_from_own_custodied_key_public_only(monkeypatch, tmp_path, caplog):
    from lighter.signer_client import create_api_key

    priv, pub, err = create_api_key()
    assert not err and priv and pub

    _arm_durable(monkeypatch, tmp_path)
    store = custody.EnvelopeKeyStore(str(tmp_path), KEK)
    store.create(
        custody.Slot(account_index=ACCT, api_key_index=KEY),
        private_key=priv,
        public_key=pub,
    )

    with caplog.at_level("DEBUG"):
        resp = c.post("/v1/change-pub-key-payload", json=_body(), headers=TOK)
    assert resp.status_code == 200, resp.text
    j = resp.json()

    # Exact public-only response contract.
    assert set(j) == {
        "tx_type",
        "tx_info",
        "message_to_sign",
        "account_index",
        "api_key_index",
    }
    assert j["tx_type"] == 8  # SignChangePubKey tx type
    assert j["account_index"] == ACCT
    assert j["api_key_index"] == KEY
    assert isinstance(j["message_to_sign"], str) and j["message_to_sign"]

    # tx_info is valid JSON carrying an EMPTY L1Sig (the API adds the owner sig) and
    # registers the signer's OWN custodied public key.
    import json as _json

    tx_info = _json.loads(j["tx_info"])
    assert tx_info["L1Sig"] == ""
    assert tx_info["PubKey"] == pub or tx_info.get("PubKey") == pub

    # The custodied private key NEVER appears in the response body or logs, and no
    # forbidden field name is present.
    assert priv not in resp.text
    assert priv not in caplog.text
    for token in ("private", "secret", "seed", "mnemonic", "privkey", "export"):
        assert token not in {k.lower() for k in j}


@sdk
def test_does_not_accept_or_use_a_caller_public_key(monkeypatch, tmp_path):
    """The endpoint ignores any extra fields and registers only its OWN custodied key."""
    from lighter.signer_client import create_api_key

    priv, pub, err = create_api_key()
    assert not err
    _arm_durable(monkeypatch, tmp_path)
    store = custody.EnvelopeKeyStore(str(tmp_path), KEK)
    store.create(
        custody.Slot(account_index=ACCT, api_key_index=KEY),
        private_key=priv,
        public_key=pub,
    )
    # Attempt to smuggle a foreign public key; the schema drops unknown fields and the
    # signer uses its own custodied public key regardless.
    body = _body()
    body["new_public_key"] = "0xATTACKER-CONTROLLED-PUBLIC-KEY-000000000000"
    resp = c.post("/v1/change-pub-key-payload", json=body, headers=TOK)
    assert resp.status_code == 200, resp.text
    import json as _json

    tx_info = _json.loads(resp.json()["tx_info"])
    assert "ATTACKER" not in resp.text
    assert tx_info["PubKey"] == pub
