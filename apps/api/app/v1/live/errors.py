"""Stable typed error codes for the ``/v1/live`` surface (Plan 5).

Frontends switch on these codes, never on message text. Raw provider / venue /
database / signer / SDK errors are never exposed — they are mapped to one of
these families with a safe, generic message.
"""
from __future__ import annotations

from enum import StrEnum


class LiveErrorCode(StrEnum):
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    AGENT_NOT_FOUND = "AGENT_NOT_FOUND"
    AGENT_ACCESS_DENIED = "AGENT_ACCESS_DENIED"
    ENVIRONMENT_MISMATCH = "ENVIRONMENT_MISMATCH"
    VERSION_STALE = "VERSION_STALE"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    INVALID_STATE_TRANSITION = "INVALID_STATE_TRANSITION"
    MAINNET_BLOCKED = "MAINNET_BLOCKED"
    READINESS_BLOCKED = "READINESS_BLOCKED"
    ELIGIBILITY_NOT_APPROVED = "ELIGIBILITY_NOT_APPROVED"
    EMAIL_NOT_VERIFIED = "EMAIL_NOT_VERIFIED"
    PUSH_NOT_READY = "PUSH_NOT_READY"
    CONTRACT_REGISTRY_UNVERIFIED = "CONTRACT_REGISTRY_UNVERIFIED"
    WRONG_CHAIN = "WRONG_CHAIN"
    WALLET_MISMATCH = "WALLET_MISMATCH"
    DEPOSIT_INTENT_EXPIRED = "DEPOSIT_INTENT_EXPIRED"
    DEPOSIT_CONFLICT = "DEPOSIT_CONFLICT"
    LIGHTER_COLLATERAL_PENDING = "LIGHTER_COLLATERAL_PENDING"
    CREATION_FEE_REQUIRED = "CREATION_FEE_REQUIRED"
    REFUND_OWED = "REFUND_OWED"
    EFFECTIVE_RISK_AUTHORIZATION_REQUIRED = "EFFECTIVE_RISK_AUTHORIZATION_REQUIRED"
    RECONCILIATION_DIRTY = "RECONCILIATION_DIRTY"
    UNKNOWN_EXECUTION = "UNKNOWN_EXECUTION"
    EMERGENCY_EXIT_ACTIVE = "EMERGENCY_EXIT_ACTIVE"
    EMERGENCY_EXIT_INCOMPLETE = "EMERGENCY_EXIT_INCOMPLETE"
    RECOVERY_BLOCKED = "RECOVERY_BLOCKED"
    MANUAL_RECOVERY_REQUIRED = "MANUAL_RECOVERY_REQUIRED"
    CREDENTIAL_REVOCATION_PENDING_USER_ACTION = "CREDENTIAL_REVOCATION_PENDING_USER_ACTION"
    EXTERNAL_GATE_BLOCKED = "EXTERNAL_GATE_BLOCKED"
    # Plan 7 Phase 3A — trade proposals / non-submitting state machine.
    SUBMISSION_DISABLED = "SUBMISSION_DISABLED"
    PROPOSAL_NOT_FOUND = "PROPOSAL_NOT_FOUND"
    PROPOSAL_EXPIRED = "PROPOSAL_EXPIRED"
    DUPLICATE_PROPOSAL = "DUPLICATE_PROPOSAL"
    AUTONOMY_NOT_ALLOWED = "AUTONOMY_NOT_ALLOWED"
    # Plan 7 Phase 3B — strategy evaluation / signal generation.
    STRATEGY_SPEC_INVALID = "STRATEGY_SPEC_INVALID"
    STRATEGY_NO_MARKET_DATA = "STRATEGY_NO_MARKET_DATA"
    STRATEGY_DATA_STALE = "STRATEGY_DATA_STALE"
    # Plan 7 Phase 3C — risk engine.
    RISK_BLOCKED = "RISK_BLOCKED"
    RISK_HALTED = "RISK_HALTED"
    VALIDATION_ERROR = "VALIDATION_ERROR"


# HTTP status per error family (safe defaults; never leak internals).
_STATUS: dict[LiveErrorCode, int] = {
    LiveErrorCode.AUTHENTICATION_REQUIRED: 401,
    LiveErrorCode.AGENT_NOT_FOUND: 404,
    LiveErrorCode.AGENT_ACCESS_DENIED: 403,
    LiveErrorCode.ENVIRONMENT_MISMATCH: 409,
    LiveErrorCode.VERSION_STALE: 409,
    LiveErrorCode.IDEMPOTENCY_CONFLICT: 409,
    LiveErrorCode.INVALID_STATE_TRANSITION: 409,
    LiveErrorCode.MAINNET_BLOCKED: 409,
    LiveErrorCode.READINESS_BLOCKED: 409,
    LiveErrorCode.ELIGIBILITY_NOT_APPROVED: 409,
    LiveErrorCode.EMAIL_NOT_VERIFIED: 409,
    LiveErrorCode.PUSH_NOT_READY: 409,
    LiveErrorCode.CONTRACT_REGISTRY_UNVERIFIED: 409,
    LiveErrorCode.WRONG_CHAIN: 409,
    LiveErrorCode.WALLET_MISMATCH: 409,
    LiveErrorCode.DEPOSIT_INTENT_EXPIRED: 409,
    LiveErrorCode.DEPOSIT_CONFLICT: 409,
    LiveErrorCode.LIGHTER_COLLATERAL_PENDING: 409,
    LiveErrorCode.CREATION_FEE_REQUIRED: 409,
    LiveErrorCode.REFUND_OWED: 409,
    LiveErrorCode.EFFECTIVE_RISK_AUTHORIZATION_REQUIRED: 409,
    LiveErrorCode.RECONCILIATION_DIRTY: 409,
    LiveErrorCode.UNKNOWN_EXECUTION: 409,
    LiveErrorCode.EMERGENCY_EXIT_ACTIVE: 409,
    LiveErrorCode.EMERGENCY_EXIT_INCOMPLETE: 409,
    LiveErrorCode.RECOVERY_BLOCKED: 409,
    LiveErrorCode.MANUAL_RECOVERY_REQUIRED: 409,
    LiveErrorCode.CREDENTIAL_REVOCATION_PENDING_USER_ACTION: 409,
    LiveErrorCode.EXTERNAL_GATE_BLOCKED: 409,
    LiveErrorCode.SUBMISSION_DISABLED: 409,
    LiveErrorCode.PROPOSAL_NOT_FOUND: 404,
    LiveErrorCode.PROPOSAL_EXPIRED: 409,
    LiveErrorCode.DUPLICATE_PROPOSAL: 409,
    LiveErrorCode.AUTONOMY_NOT_ALLOWED: 409,
    LiveErrorCode.STRATEGY_SPEC_INVALID: 422,
    LiveErrorCode.STRATEGY_NO_MARKET_DATA: 409,
    LiveErrorCode.STRATEGY_DATA_STALE: 409,
    LiveErrorCode.RISK_BLOCKED: 409,
    LiveErrorCode.RISK_HALTED: 409,
    LiveErrorCode.VALIDATION_ERROR: 422,
}


class LiveApiError(Exception):
    """A typed, safe-to-expose error for the live surface."""

    def __init__(self, code: LiveErrorCode, message: str | None = None) -> None:
        self.code = code
        self.message = message or code.value.replace("_", " ").lower()
        super().__init__(f"{code.value}: {self.message}")

    @property
    def status_code(self) -> int:
        return _STATUS.get(self.code, 400)

    def to_envelope(self) -> dict:
        """The stable JSON body: a code the frontend switches on + a safe message."""
        return {"error": {"code": self.code.value, "message": self.message}}
