"""Phase 11 signer denial proofs (live-testnet safety guarantees).

Proves the isolated Lighter signer is fail-closed and can never fabricate a
success:

  4. A well-formed **testnet create-order** returns **503** today -- the signer
     is not wired (facts unverified), so it NEVER returns a fabricated success.
  6. **Withdrawal / transfer / generic-sign** operations are DENIED (403) by the
     operation allowlist.
  7. A **non-testnet / mainnet** environment is DENIED (403). (The venue-URL half
     of proof 7 -- ``lighter_base_url`` failing closed -- is asserted on the API
     side in ``apps/api/app/tests/trading/test_phase11_live_guards.py``.)

Uses the service's own FastAPI TestClient and a valid internal token from its
settings, mirroring the existing ``tests/test_service.py`` conventions. Fully
offline: nothing here touches a network or a real venue.
"""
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
    return f"phase11-idem-{_n[0]}"


def _order(
    operation="create_order",
    environment="testnet",
    expires_in_ms=60_000,
    fencing_token=1,
    idempotency_key=None,
):
    return {
        "operation": operation,
        "environment": environment,
        "agent_id": 1,
        "lighter_account_index": 10,
        "api_key_index": 0,
        "market_id": 1,
        "payload": {},
        "request_id": "phase11",
        "idempotency_key": idempotency_key or _key(),
        "fencing_token": fencing_token,
        "expires_at_ms": int(time.time() * 1000) + expires_in_ms,
    }


# --------------------------------------------------------------------------- #
# Proof 4: signer unavailable -> 503 for a valid testnet order (never success).
# --------------------------------------------------------------------------- #
def test_signer_unavailable_causes_failure():
    """A well-formed testnet create-order returns 503, never a fabricated fill.

    The service ships with submission disabled and venue facts unverified, so
    even a fully valid request fails closed at the submission gate. The response
    is 503 with the ``LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED`` reason -- there
    is no success/2xx path in the current build.
    """
    resp = c.post("/v1/order", json=_order(operation="create_order"), headers=TOK)
    assert resp.status_code == 503
    # It is fail-closed, not a success masquerading as data.
    assert resp.status_code not in (200, 201, 202)
    assert "UNVERIFIED" in resp.json()["detail"]


def test_signer_readiness_is_not_ready():
    """The signer advertises readiness=false with the venue-facts reason.

    A caller checking readiness must see the fail-closed posture, so it can never
    conclude the signer is able to submit.
    """
    body = c.get("/readiness").json()
    assert body["ready"] is False
    assert body["submission_enabled"] is False
    assert body["venue_facts_verified"] is False
    assert body["reason"] == "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"


# --------------------------------------------------------------------------- #
# Proof 6: withdrawal / transfer / generic-sign operations are DENIED (403).
# --------------------------------------------------------------------------- #
def test_withdrawal_requests_are_denied():
    """The op allowlist denies withdrawal/transfer/generic-sign with 403.

    These operations move funds or grant arbitrary signing and are outside the
    typed Purp order union the signer accepts; each is rejected before any
    submission decision is reached.
    """
    denied_ops = (
        "withdraw",
        "transfer",
        "sign_bytes",
        "generic_sdk_call",
        "arbitrary_transaction",
        "change_api_key",
        "create_api_key",
        "create_sub_account",
        "stake_assets",
    )
    for op in denied_ops:
        resp = c.post("/v1/order", json=_order(operation=op), headers=TOK)
        assert resp.status_code == 403, f"operation {op!r} was not denied"


def test_unknown_operation_is_denied():
    """An operation outside the allowlist is denied 403 (default-deny)."""
    resp = c.post("/v1/order", json=_order(operation="frobnicate"), headers=TOK)
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Proof 7 (signer half): a non-testnet / mainnet environment is DENIED (403).
# --------------------------------------------------------------------------- #
def test_mainnet_requests_are_denied():
    """A non-testnet environment is denied 403; mainnet never reaches submission.

    The signer is environment-bound to testnet. A mainnet (or any non-testnet)
    request is rejected before submission -- this test never actually contacts a
    mainnet venue.
    """
    for env in ("mainnet", "prod", "production", "MAINNET"):
        resp = c.post("/v1/order", json=_order(environment=env), headers=TOK)
        assert resp.status_code == 403, f"environment {env!r} was not denied"
