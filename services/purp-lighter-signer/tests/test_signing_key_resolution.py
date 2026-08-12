"""Signing-key resolution precedence + fail-closed custody fallback (GAP 1).

The signer must be able to sign with the durably-custodied trading key (generated
via /v1/generate-api-key and stored AES-GCM envelope-encrypted) — not only with the
``LIGHTER_API_PRIVATE_KEY`` env secret. These tests exercise the resolution logic
OFFLINE (no SDK, no network):

  * env key wins when present (existing behaviour many tests rely on);
  * durable custody key is used when the env key is absent;
  * neither present -> fail closed (503 "no api key configured");
  * any custody error (corruption / wrong KEK / missing slot) -> fail closed with a
    SANITIZED 503 — never a plaintext-key path;
  * the resolved private key NEVER appears in an exception message or a log line;
  * the readiness ``api_key_configured`` boolean reflects an env OR a custody key
    for the configured slot, and stays a boolean (never key material).
"""
import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import custody  # noqa: E402
from app import main  # noqa: E402
from app.main import app  # noqa: E402

KEK = "66" * 32  # fixed 32-byte hex KEK; never a real value
ENV_PRIVATE = "0xENV-PRIVATE-DO-NOT-LEAK-1111111111111111111111"
CUSTODY_PRIVATE = "0xCUSTODY-PRIVATE-DO-NOT-LEAK-2222222222222222"
CUSTODY_PUBLIC = "0xPUBLIC-RESOLVE-035de46c44b0000000000000000000"

ACCT = 7
KEY = 0

c = TestClient(app)


def _resolved(account_index=ACCT, api_key_index=KEY, operation="create_order"):
    return main._ResolvedOrder(
        operation=operation,
        account_index=account_index,
        api_key_index=api_key_index,
        market_index=1,
        payload={},
    )


def _arm_durable(monkeypatch, tmp_path, kek=KEK):
    monkeypatch.setenv("PURP_SIGNER_DURABLE_CUSTODY", "true")
    monkeypatch.setenv("PURP_SIGNER_CUSTODY_DIR", str(tmp_path))
    monkeypatch.setenv("PURP_SIGNER_MASTER_KEK", kek)


def _seed_custody_key(tmp_path, kek=KEK, account_index=ACCT, api_key_index=KEY):
    store = custody.EnvelopeKeyStore(str(tmp_path), kek)
    slot = custody.Slot(account_index=account_index, api_key_index=api_key_index)
    store.create(slot, private_key=CUSTODY_PRIVATE, public_key=CUSTODY_PUBLIC)


# --------------------------------------------------------------------------- #
# Precedence
# --------------------------------------------------------------------------- #
def test_env_key_wins_even_when_custody_present(monkeypatch, tmp_path):
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path)
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", ENV_PRIVATE)
    assert main._resolve_signing_key(_resolved()) == ENV_PRIVATE


def test_custody_key_used_when_env_absent(monkeypatch, tmp_path):
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    assert main._resolve_signing_key(_resolved()) == CUSTODY_PRIVATE


def test_custody_slot_comes_from_resolved_order(monkeypatch, tmp_path):
    # A key is stored ONLY for (ACCT, KEY); resolving a DIFFERENT slot must not
    # return it — it fails closed rather than signing with the wrong key.
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path, account_index=ACCT, api_key_index=KEY)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    with pytest.raises(HTTPException) as exc:
        main._resolve_signing_key(_resolved(account_index=ACCT + 1))
    assert exc.value.status_code == 503


def test_fail_closed_when_neither_env_nor_custody(monkeypatch):
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("PURP_SIGNER_DURABLE_CUSTODY", raising=False)
    with pytest.raises(HTTPException) as exc:
        main._resolve_signing_key(_resolved())
    assert exc.value.status_code == 503
    assert exc.value.detail == "no api key configured"


# --------------------------------------------------------------------------- #
# Custody errors fail closed with a SANITIZED reason (never a key path/material).
# --------------------------------------------------------------------------- #
def test_corrupt_custody_secret_fails_closed_sanitized(monkeypatch, tmp_path):
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    # Corrupt ONLY the secret ciphertext so the public header stays readable (the
    # gate would pass) but decryption fails closed inside _resolve_signing_key.
    slot = custody.Slot(account_index=ACCT, api_key_index=KEY)
    path = tmp_path / slot.filename()
    record = json.loads(path.read_text(encoding="utf-8"))
    ct = record["secret"]["ciphertext"]
    record["secret"]["ciphertext"] = ("A" if ct[0] != "A" else "B") + ct[1:]
    path.write_text(json.dumps(record, separators=(",", ":"), sort_keys=True), encoding="utf-8")

    with pytest.raises(HTTPException) as exc:
        main._resolve_signing_key(_resolved())
    assert exc.value.status_code == 503
    # Sanitized: no key material, no filesystem path, no "custody dir" leak.
    detail = str(exc.value.detail)
    assert CUSTODY_PRIVATE not in detail
    assert str(tmp_path) not in detail
    assert detail == "signing key unavailable"


def test_wrong_kek_fails_closed(monkeypatch, tmp_path):
    _seed_custody_key(tmp_path, kek=KEK)  # sealed under KEK
    _arm_durable(monkeypatch, tmp_path, kek="77" * 32)  # different KEK
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    with pytest.raises(HTTPException) as exc:
        main._resolve_signing_key(_resolved())
    assert exc.value.status_code == 503
    assert CUSTODY_PRIVATE not in str(exc.value.detail)


def test_resolved_key_never_in_exception_or_logs(monkeypatch, tmp_path, caplog):
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    with caplog.at_level(logging.DEBUG):
        key = main._resolve_signing_key(_resolved())
    assert key == CUSTODY_PRIVATE  # resolved correctly for internal use...
    # ...but it must never have been logged during resolution.
    assert CUSTODY_PRIVATE not in caplog.text


# --------------------------------------------------------------------------- #
# Gate + readiness reflect the custody key WITHOUT exposing it.
# --------------------------------------------------------------------------- #
def test_signing_key_available_reflects_precedence(monkeypatch, tmp_path):
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("PURP_SIGNER_DURABLE_CUSTODY", raising=False)
    assert main._signing_key_available(ACCT, KEY) is False
    _arm_durable(monkeypatch, tmp_path)
    assert main._signing_key_available(ACCT, KEY) is False  # no record yet
    _seed_custody_key(tmp_path)
    assert main._signing_key_available(ACCT, KEY) is True
    # A different slot is still unavailable.
    assert main._signing_key_available(ACCT + 1, KEY) is False


def test_readiness_api_key_configured_reflects_custody(monkeypatch, tmp_path):
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    # Fence pins the slot so readiness can name the custody slot.
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCT))
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", str(KEY))
    body = c.get("/readiness").json()
    assert body["api_key_configured"] is True
    assert isinstance(body["api_key_configured"], bool)
    # No key material anywhere in the readiness view.
    assert CUSTODY_PRIVATE not in json.dumps(body)


def test_readiness_env_only_when_fence_unset(monkeypatch, tmp_path):
    # Durable custody has a key, but with the fence UNSET we cannot name the slot,
    # so api_key_configured keeps the prior env-key behaviour (False here).
    _arm_durable(monkeypatch, tmp_path)
    _seed_custody_key(tmp_path)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", raising=False)
    body = c.get("/readiness").json()
    assert body["api_key_configured"] is False


def test_readiness_env_key_sets_configured_true(monkeypatch):
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", ENV_PRIVATE)
    monkeypatch.delenv("PURP_SIGNER_DURABLE_CUSTODY", raising=False)
    body = c.get("/readiness").json()
    assert body["api_key_configured"] is True
    assert ENV_PRIVATE not in json.dumps(body)
