"""Eligibility & wallet-screening compliance services (Plan 4).

Pure, versioned-policy-driven action mapping (Decision A2) plus append-only
decision recording. Provider ports fail closed in production; only explicit
test fixtures may return a positive decision.
"""
from __future__ import annotations

from app.trading.compliance.eligibility import (
    EligibilityAction,
    EligibilityPolicy,
    EligibilityService,
    EligibilityState,
    ReasonCode,
    default_policy,
    eligibility_action,
    is_current_approved,
)
from app.trading.compliance.wallet_screening import (
    EligibilityContribution,
    ScreeningResult,
    WalletScreeningService,
    screening_to_eligibility,
)

__all__ = [
    "EligibilityAction",
    "EligibilityPolicy",
    "EligibilityService",
    "EligibilityState",
    "ReasonCode",
    "default_policy",
    "eligibility_action",
    "is_current_approved",
    "EligibilityContribution",
    "ScreeningResult",
    "WalletScreeningService",
    "screening_to_eligibility",
]
