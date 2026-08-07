"""Complete black-box denial suite for the isolated Lighter signer.

Proves — through the public HTTP surface only, with no SDK/network — that the
signer is fail-closed: it denies every non-order operation, every mis-fenced or
stale request, every auth failure, and exposes no route for generic signing /
withdrawal / transfer / key export. It also proves no configured secret ever
appears in a denial response body.
"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}
_n = [0]


def _key():
    _n[0] += 1
    return f"blackbox-{_n[0]}-{time.time_ns()}"


def _order(
    operation="create_order",
    environment="testnet",
    expires_in_ms=60_000,
    fencing_token=1,
    idempotency_key=None,
    account_index=10,
    api_key_index=0,
    market_id=1,
):
    return {
        "operation": operation,
        "environment": environment,
        "agent_id": 1,
        "lighter_account_index": account_index,
        "api_key_index": api_key_index,
        "market_id": market_id,
        "payload": {},
        "request_id": "blackbox",
        "idempotency_key": idempotency_key or _key(),
        "fencing_token": fencing_token,
        "expires_at_ms": int(time.time() * 1000) + expires_in_ms,
    }


# --------------------------------------------------------------------------- #
# Operation allowlist: every fund-moving / generic-signing op is denied 403.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "op",
    [
        "withdraw",
        "transfer",
        "sign_bytes",
        "generic_sdk_call",
        "arbitrary_transaction",
        "change_api_key",
        "create_api_key",
    ],
)
def test_forbidden_operation_denied(op):
    resp = c.post("/v1/order", json=_order(operation=op), headers=TOK)
    assert resp.status_code == 403, f"{op!r} was not denied"


# --------------------------------------------------------------------------- #
# Request-shape gates: expiry (400) and replay (409).
# --------------------------------------------------------------------------- #
def test_expired_request_denied():
    body = _order(operation="cancel_order")
    body["expires_at_ms"] = int(time.time() * 1000) - 5_000
    assert c.post("/v1/order", json=body, headers=TOK).status_code == 400


def test_replayed_idempotency_key_denied():
    k = _key()
    first = c.post("/v1/order", json=_order(operation="cancel_order", idempotency_key=k), headers=TOK)
    assert first.status_code == 503  # passed validation, fails closed at submission
    second = c.post("/v1/order", json=_order(operation="cancel_order", idempotency_key=k), headers=TOK)
    assert second.status_code == 409  # replay of the same idempotency key


# --------------------------------------------------------------------------- #
# Index fencing: a request outside the signer's bound coordinates is denied 403,
# BEFORE any submission decision or SDK construction (no SDK needed to prove it).
# --------------------------------------------------------------------------- #
@pytest.fixture()
def fenced(monkeypatch):
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", "10")
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", "0")
    monkeypatch.setenv("PURP_LIGHTER_FENCED_MARKET_INDEX", "1")


def test_wrong_account_index_denied(fenced):
    resp = c.post("/v1/order", json=_order(account_index=999), headers=TOK)
    assert resp.status_code == 403


def test_wrong_api_key_index_denied(fenced):
    resp = c.post("/v1/order", json=_order(api_key_index=999), headers=TOK)
    assert resp.status_code == 403


def test_wrong_market_id_denied(fenced):
    resp = c.post("/v1/order", json=_order(market_id=999), headers=TOK)
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Authentication: missing header (401) and wrong token (401) on valid bodies.
# --------------------------------------------------------------------------- #
def test_missing_internal_token_denied():
    # A well-formed body with NO X-Internal-Token header -> 401 (auth, not 422).
    resp = c.post("/v1/order", json=_order())
    assert resp.status_code == 401


def test_wrong_internal_token_denied():
    resp = c.post("/v1/order", json=_order(), headers={"x-internal-token": "wrong"})
    assert resp.status_code == 401


# --------------------------------------------------------------------------- #
# No generic-signing / fund-moving / key-export route exists at all.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "path",
    ["/sign_bytes", "/v1/sign", "/v1/withdraw", "/v1/transfer", "/v1/export-key", "/v1/sdk"],
)
def test_no_dangerous_route_exists(path):
    resp = c.post(path, json={}, headers=TOK)
    assert resp.status_code in (404, 405), f"{path} unexpectedly exists ({resp.status_code})"


# --------------------------------------------------------------------------- #
# API-key export is impossible: no configured secret appears in a denial body
# (denied POST) nor in the unauthenticated readiness body.
# --------------------------------------------------------------------------- #
def test_secret_never_appears_in_denial_bodies(monkeypatch):
    dummy_key = "DUMMY_PRIVATE_KEY_export_should_be_impossible_0123456789"
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", dummy_key)

    denied = c.post("/v1/order", json=_order(operation="withdraw"), headers=TOK)
    assert denied.status_code == 403
    assert dummy_key not in denied.text

    ready = c.get("/readiness")
    assert dummy_key not in ready.text
    assert ready.json()["api_key_configured"] is True
