"""End-to-end durable-custody wiring for /v1/generate-api-key + /readiness.

With durable custody armed (``PURP_SIGNER_DURABLE_CUSTODY=true`` + a mounted volume
dir + a master KEK), a keygen POST persists the private key envelope-encrypted on
the volume, a repeat POST replays ``created=false`` from that durable record, and
the private key is NEVER present in any response. /readiness then reports
``custody.encrypted_key_present`` true. There is deliberately no HTTP path that can
export the private key.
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

FAKE_PRIVATE = "0xPRIVATE-DURABLE-E2E-DO-NOT-LEAK-deadbeefcafef00d"
FAKE_PUBLIC = "0xPUBLIC-DURABLE-035de46c44b0000000000000000000000"
KEK = "55" * 32  # fixed 32-byte hex KEK; never a real value


@pytest.fixture
def durable_env(monkeypatch, tmp_path):
    """Arm durable custody against a fresh tmp volume + fixed KEK, keygen stubbed."""
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path))
    monkeypatch.setenv("PURP_SIGNER_MASTER_KEK", KEK)
    for var in (
        "PURP_LIGHTER_FENCED_ACCOUNT_INDEX",
        "PURP_LIGHTER_FENCED_API_KEY_INDEX",
        "PURP_LIGHTER_FENCED_MARKET_INDEX",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(main, "_sdk_generate_keypair", lambda: (FAKE_PRIVATE, FAKE_PUBLIC))
    return tmp_path


def _body(account_index=321, api_key_index=0):
    return {"account_index": account_index, "api_key_index": api_key_index}


def test_durable_generate_persists_and_replays(durable_env, tmp_path):
    # Readiness before any key: volume + KEK present, no encrypted record yet.
    pre = c.get("/readiness").json()["custody"]
    assert pre["durable_enabled"] is True
    assert pre["volume_present"] is True
    assert pre["kek_present"] is True
    assert pre["encrypted_key_present"] is False

    # First POST creates + persists the envelope on disk.
    first = c.post("/v1/generate-api-key", json=_body(), headers=TOK)
    assert first.status_code == 200
    jf = first.json()
    assert jf["created"] is True
    assert jf["public_key"] == FAKE_PUBLIC
    assert set(jf) == {
        "account_index",
        "api_key_index",
        "public_key",
        "fingerprint",
        "created",
        "service",
    }
    # The private key is NEVER in the response.
    assert FAKE_PRIVATE not in first.text

    # A ciphertext record now exists on the volume, and it does NOT contain the
    # plaintext private key.
    records = list(tmp_path.glob("apikey-*.json"))
    assert len(records) == 1
    assert FAKE_PRIVATE.encode("utf-8") not in records[0].read_bytes()

    # Second POST replays created=false from durable storage (no regeneration).
    second = c.post("/v1/generate-api-key", json=_body(), headers=TOK)
    assert second.status_code == 200
    js = second.json()
    assert js["created"] is False
    assert js["public_key"] == jf["public_key"]
    assert js["fingerprint"] == jf["fingerprint"]
    assert FAKE_PRIVATE not in second.text

    # Readiness now reports an encrypted key is present.
    post = c.get("/readiness").json()["custody"]
    assert post["encrypted_key_present"] is True

    # The signer CAN recover the exact secret internally (durable), but this is
    # only reachable via the store API, never over HTTP.
    store = custody.EnvelopeKeyStore(str(tmp_path), KEK)
    slot = custody.Slot(account_index=321, api_key_index=0)
    assert store.load_secret(slot) == FAKE_PRIVATE


def test_durable_custody_unavailable_fails_closed(monkeypatch, tmp_path):
    # Durable enabled but the volume dir is missing -> 503 (never a plaintext path).
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path / "nope"))
    monkeypatch.setenv("PURP_SIGNER_MASTER_KEK", KEK)
    monkeypatch.setattr(main, "_sdk_generate_keypair", lambda: (FAKE_PRIVATE, FAKE_PUBLIC))
    resp = c.post("/v1/generate-api-key", json=_body(999), headers=TOK)
    assert resp.status_code == 503
    assert FAKE_PRIVATE not in resp.text


def test_durable_missing_kek_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path))
    monkeypatch.delenv("PURP_SIGNER_MASTER_KEK", raising=False)
    monkeypatch.setattr(main, "_sdk_generate_keypair", lambda: (FAKE_PRIVATE, FAKE_PUBLIC))
    resp = c.post("/v1/generate-api-key", json=_body(998), headers=TOK)
    assert resp.status_code == 503
    assert FAKE_PRIVATE not in resp.text


def test_no_http_path_exports_private_key(durable_env):
    # Provision a durable key, then prove no route can return it.
    c.post("/v1/generate-api-key", json=_body(777), headers=TOK)
    # No export-style endpoints exist (all 404), and the OpenAPI schema is disabled.
    for path in (
        "/v1/export-api-key",
        "/v1/private-key",
        "/v1/generate-api-key/secret",
        "/v1/reveal",
        "/sign_bytes",
    ):
        assert c.get(path, headers=TOK).status_code == 404
        assert c.post(path, json=_body(777), headers=TOK).status_code == 404
    # The only keygen route returns public material only; a fresh call for the same
    # slot replays created=false and still carries no secret.
    replay = c.post("/v1/generate-api-key", json=_body(777), headers=TOK)
    assert replay.status_code == 200
    assert replay.json()["created"] is False
    assert FAKE_PRIVATE not in replay.text
    for token in ("private", "secret", "seed", "mnemonic", "privkey", "export"):
        assert token not in {k.lower() for k in replay.json()}
