"""Stable error codes and envelopes for the versioned runtime API."""
from __future__ import annotations

import secrets
from enum import StrEnum
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from .redaction import redact_bounded_details, redact_secrets


class ErrorCode(StrEnum):
    RUNTIME_AUTH_REQUIRED = "RUNTIME_AUTH_REQUIRED"
    INVALID_CREDENTIAL = "INVALID_CREDENTIAL"
    CREDENTIAL_REVOKED = "CREDENTIAL_REVOKED"
    CREDENTIAL_EXPIRED = "CREDENTIAL_EXPIRED"
    SCOPE_DENIED = "SCOPE_DENIED"
    ENVIRONMENT_DENIED = "ENVIRONMENT_DENIED"
    DEPLOYMENT_UNAVAILABLE = "DEPLOYMENT_UNAVAILABLE"
    UPGRADE_REQUIRED = "UPGRADE_REQUIRED"
    AGENT_VERSION_MISMATCH = "AGENT_VERSION_MISMATCH"
    RATE_LIMITED = "RATE_LIMITED"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNSUPPORTED_MARKET = "UNSUPPORTED_MARKET"
    MARKET_UNAVAILABLE = "MARKET_UNAVAILABLE"
    MARKET_STALE = "MARKET_STALE"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    IDEMPOTENCY_REPLAY = "IDEMPOTENCY_REPLAY"
    READINESS_RESTRICTED = "READINESS_RESTRICTED"
    EXECUTION_DISABLED = "EXECUTION_DISABLED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    RISK_REJECTED = "RISK_REJECTED"
    # Phase 4 investor accounting.
    NAV_UNAVAILABLE = "NAV_UNAVAILABLE"
    INSUFFICIENT_BALANCE = "INSUFFICIENT_BALANCE"
    INSUFFICIENT_SHARES = "INSUFFICIENT_SHARES"
    CAPACITY_EXCEEDED = "CAPACITY_EXCEEDED"
    DEPOSITS_DISABLED = "DEPOSITS_DISABLED"
    WITHDRAWALS_DISABLED = "WITHDRAWALS_DISABLED"
    PAPER_TRADING_DISABLED = "PAPER_TRADING_DISABLED"
    VAULT_INSOLVENT = "VAULT_INSOLVENT"
    QUOTE_TOLERANCE_EXCEEDED = "QUOTE_TOLERANCE_EXCEEDED"
    FEE_LOCKED = "FEE_LOCKED"
    ACCOUNTING_MISMATCH = "ACCOUNTING_MISMATCH"
    # Phase 5A public marketplace explore.
    CURSOR_INVALID = "CURSOR_INVALID"
    AGENT_NOT_FOUND = "AGENT_NOT_FOUND"
    DEVELOPER_NOT_FOUND = "DEVELOPER_NOT_FOUND"
    # Phase 6 WS2 admin controls.
    MARKET_DISABLED = "MARKET_DISABLED"
    # Plan 7 runtime -> proposal bridge.
    PROPOSAL_NOT_FOUND = "PROPOSAL_NOT_FOUND"


class V1Error(Exception):
    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = str(redact_secrets(message))[:512]
        self.details = redact_bounded_details(details or {})


def request_id(request: Request) -> str:
    """Return the trusted request ID, creating one when called outside middleware."""
    current = getattr(request.state, "request_id", None)
    if current:
        return current
    current = f"req_{secrets.token_hex(16)}"
    request.state.request_id = current
    return current


def error_response(request: Request, error: V1Error) -> JSONResponse:
    current_request_id = request_id(request)
    # Phase 6 WS3 Task 3: stamp the bounded error code on request state so the
    # HTTP metrics middleware (`main.py`) can label `purp_http_requests_total`
    # with it without re-parsing the JSON response body it builds below.
    request.state.error_code = error.code
    return JSONResponse(
        status_code=error.status_code,
        content={
            "code": error.code,
            "message": error.message,
            "request_id": current_request_id,
            "details": error.details,
        },
        headers={"x-request-id": current_request_id},
    )
