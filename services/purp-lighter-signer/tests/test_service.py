"""purp-lighter-signer fail-closed contract tests."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("PURP_SIGNER_INTERNAL_TOKEN", "test-token")

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

c = TestClient(app)
TOK = {"x-internal-token": "test-token"}


def _order(operation="create_order", environment="testnet"):
    return {
        "operation": operation, "environment": environment, "agent_id": 1,
        "lighter_account_index": 10, "api_key_index": 0, "market_id": 1, "payload": {},
        "request_id": "r1", "idempotency_key": "i1", "fencing_token": 1, "expires_at_ms": 1,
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


def test_denied_operation_rejected():
    for op in ("withdraw", "transfer", "change_api_key", "sign_bytes", "generic_sdk_call"):
        assert c.post("/v1/order", json=_order(operation=op), headers=TOK).status_code == 403


def test_testnet_only():
    assert c.post("/v1/order", json=_order(environment="mainnet"), headers=TOK).status_code == 403


def test_allowed_op_fails_closed_503():
    # allowed op passes the allowlist but submission/venue facts are disabled -> 503
    assert c.post("/v1/order", json=_order(operation="cancel_order"), headers=TOK).status_code == 503


def test_no_generic_sign_endpoint():
    assert c.post("/sign_bytes", json={}, headers=TOK).status_code == 404
