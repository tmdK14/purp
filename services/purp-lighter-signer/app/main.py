"""purp-lighter-signer — isolated Lighter order signer (Plan 6, testnet-only).

Security posture (fail-closed):
- PRIVATE networking only; no public domain (see railway.toml).
- Holds the Lighter API private key ONLY via this service's own secret env
  (LIGHTER_API_PRIVATE_KEY); it is never present in purp-api / purp-worker / frontends.
- Accepts ONLY the typed Purp order operation union. No generic sign-bytes, no generic
  SDK invocation, no withdrawal / transfer / api-key / account / subaccount / staking.
- Reports readiness=false with reason LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED and keeps
  submission disabled (PURP_LIGHTER_SUBMISSION_ENABLED must be explicitly true AND facts
  verified) until the Robinhood-Lighter deployment facts are confirmed.
- Requires an internal shared-secret token on every request.

This scaffold deliberately does NOT sign or submit anything: order handling returns
503 fail-closed. Wiring the actual SDK signer is gated on venue-facts verification.
"""
from __future__ import annotations

import hmac
import os
import time
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

# Reuse the shared boundary allowlist so the service and app agree on the op set.
try:
    from app.signer.lighter_boundary import (  # type: ignore
        VENUE_FACTS_UNVERIFIED,
        assert_allowed_operation,
        SignerBoundaryError,
    )
except Exception:  # standalone container without the api package on path
    VENUE_FACTS_UNVERIFIED = "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"

    _ALLOWED = {"create_order", "modify_order", "cancel_order", "cancel_all_orders"}
    _DENIED = {
        "withdraw", "transfer", "change_api_key", "create_api_key", "create_sub_account",
        "update_leverage", "update_margin", "stake_assets", "unstake_assets",
        "sign_bytes", "generic_sdk_call", "arbitrary_transaction",
    }

    class SignerBoundaryError(Exception):
        ...

    def assert_allowed_operation(op: str) -> str:
        if op in _DENIED or op not in _ALLOWED:
            raise SignerBoundaryError(f"operation {op!r} not allowed")
        return op


SERVICE_ID = os.environ.get("PURP_SIGNER_SERVICE_ID", "purp-lighter-signer")
_INTERNAL_TOKEN = os.environ.get("PURP_SIGNER_INTERNAL_TOKEN", "")
_SUBMISSION_ENABLED = os.environ.get("PURP_LIGHTER_SUBMISSION_ENABLED", "false").lower() == "true"
_VENUE_FACTS_VERIFIED = os.environ.get("PURP_LIGHTER_VENUE_FACTS_VERIFIED", "false").lower() == "true"

app = FastAPI(title="purp-lighter-signer", docs_url=None, redoc_url=None, openapi_url=None)


def _auth(token: str | None) -> None:
    if not _INTERNAL_TOKEN or not token or not hmac.compare_digest(token, _INTERNAL_TOKEN):
        raise HTTPException(status_code=401, detail="unauthorized")


class OrderRequest(BaseModel):
    operation: str
    environment: str
    agent_id: int
    lighter_account_index: int
    api_key_index: int
    market_id: int
    payload: dict[str, Any] = {}
    request_id: str
    idempotency_key: str
    fencing_token: int
    expires_at_ms: int


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": SERVICE_ID}


@app.get("/readiness")
def readiness() -> dict[str, Any]:
    ready = _VENUE_FACTS_VERIFIED and _SUBMISSION_ENABLED
    return {
        "ready": ready,
        "reason": None if ready else VENUE_FACTS_UNVERIFIED,
        "submission_enabled": _SUBMISSION_ENABLED,
        "venue_facts_verified": _VENUE_FACTS_VERIFIED,
        "service": SERVICE_ID,
    }


# In-memory idempotency/replay guard (a persistent store is injected in production).
_SEEN_KEYS: set[str] = set()


def sign_order_logic(req: "OrderRequest", now_ms: int) -> dict[str, Any]:
    """Pure request-validation + fail-closed decision (unit-testable)."""
    # 1) operation allowlist (reject withdrawal/transfer/generic/etc.)
    try:
        assert_allowed_operation(req.operation)
    except SignerBoundaryError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    # 2) environment binding (testnet-only)
    if req.environment != "testnet":
        raise HTTPException(status_code=403, detail="environment must be testnet")
    # 3) short request expiry
    if req.expires_at_ms <= 0 or now_ms > req.expires_at_ms:
        raise HTTPException(status_code=400, detail="request expired or missing expiry")
    # 4) fencing token required
    if req.fencing_token <= 0:
        raise HTTPException(status_code=400, detail="fencing_token required")
    # 5) idempotency / replay
    if req.idempotency_key in _SEEN_KEYS:
        raise HTTPException(status_code=409, detail="replayed idempotency_key")
    _SEEN_KEYS.add(req.idempotency_key)
    # 6) fail closed until venue facts verified + submission explicitly enabled
    if not (_VENUE_FACTS_VERIFIED and _SUBMISSION_ENABLED):
        raise HTTPException(status_code=503, detail=VENUE_FACTS_UNVERIFIED)
    # 7) real signing is intentionally NOT wired until facts are verified.
    raise HTTPException(status_code=503, detail="signer not wired (facts unverified)")


@app.post("/v1/order")
def sign_order(req: OrderRequest, x_internal_token: str | None = Header(default=None)) -> dict[str, Any]:
    _auth(x_internal_token)
    return sign_order_logic(req, now_ms=int(time.time() * 1000))


# There is deliberately NO /sign_bytes and NO generic SDK endpoint.
