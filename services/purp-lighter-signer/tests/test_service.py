"""purp-lighter-signer fail-closed contract tests (Plan 6)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}
_n = [0]


def _key():
    _n[0] += 1
    return f"idem-{_n[0]}"


def _order(operation="create_order", environment="testnet", expires_in_ms=60_000,
           fencing_token=1, idempotency_key=None):
    return {
        "operation": operation, "environment": environment, "agent_id": 1,
        "lighter_account_index": 10, "api_key_index": 0, "market_id": 1, "payload": {},
        "request_id": "r1", "idempotency_key": idempotency_key or _key(),
        "fencing_token": fencing_token, "expires_at_ms": int(time.time() * 1000) + expires_in_ms,
    }


def test_health_ok():
    assert c.get("/health").json()["status"] == "ok"


def test_readiness_not_ready_with_venue_reason():
    j = c.get("/readiness").json()
    assert j["ready"] is False
    assert j["reason"] == "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"
    assert j["submission_enabled"] is False


def test_requires_internal_token():
    assert c.post("/v1/order", json=_order()).status_code == 401


def test_rejects_invalid_token():
    assert c.post("/v1/order", json=_order(), headers={"x-internal-token": "wrong"}).status_code == 401


def test_denied_operation_rejected():
    for op in ("withdraw", "transfer", "change_api_key", "create_sub_account",
               "update_leverage", "sign_bytes", "generic_sdk_call"):
        assert c.post("/v1/order", json=_order(operation=op), headers=TOK).status_code == 403


def test_unknown_operation_rejected():
    assert c.post("/v1/order", json=_order(operation="frobnicate"), headers=TOK).status_code == 403


def test_environment_mismatch_rejected():
    assert c.post("/v1/order", json=_order(environment="mainnet"), headers=TOK).status_code == 403


def test_expired_request_rejected():
    body = _order(operation="cancel_order")
    body["expires_at_ms"] = int(time.time() * 1000) - 5_000  # in the past
    assert c.post("/v1/order", json=body, headers=TOK).status_code == 400


def test_missing_fencing_rejected():
    assert c.post("/v1/order", json=_order(operation="cancel_order", fencing_token=0),
                  headers=TOK).status_code == 400


def test_replayed_idempotency_key_rejected():
    k = _key()
    first = c.post("/v1/order", json=_order(operation="cancel_order", idempotency_key=k), headers=TOK)
    assert first.status_code == 503  # passed validation, fails closed on submission
    second = c.post("/v1/order", json=_order(operation="cancel_order", idempotency_key=k), headers=TOK)
    assert second.status_code == 409  # replay


def test_allowed_op_fails_closed_503():
    assert c.post("/v1/order", json=_order(operation="cancel_order"), headers=TOK).status_code == 503


def test_no_generic_sign_endpoint():
    assert c.post("/sign_bytes", json={}, headers=TOK).status_code == 404
