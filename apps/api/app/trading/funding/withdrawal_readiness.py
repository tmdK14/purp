"""Withdrawal-readiness enforcement (Plan 4).

Every blocker is an individually visible, typed reason (condition code, current
value, required value, evidence reference, checked-at). The withdrawal flow
remains user-authorized and user-signed; the trading signer must NEVER create or
sign a withdrawal (structurally guaranteed by the Plan 3 closed signer union).

A fee obligation may block a withdrawal only where product terms and legal review
permit. Until that review is recorded, enforcement is controlled by a versioned
policy flag that defaults to ``MANUAL_REVIEW`` (fail-safe) — the obligation is
reported and the withdrawal is held for manual review, never silently seized and
never silently allowed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Optional

from sqlmodel import Session

from app.trading.models.funding import WithdrawalReadinessCheck


class FeeBlockPolicy(StrEnum):
    MANUAL_REVIEW = "MANUAL_REVIEW"  # default fail-safe: hold for manual review
    BLOCK = "BLOCK"                  # legally reviewed: block until settled
    ALLOW = "ALLOW"                  # legally reviewed: do not block on fees


@dataclass(frozen=True, slots=True)
class WithdrawalReadinessInput:
    """Authoritative inputs for the readiness decision (all booleans/values are
    independently loaded from authoritative records, never user claims)."""

    agent_halted: bool
    position_flat: bool
    no_active_orders: bool
    no_unknown_orders: bool
    reconciliation_clean_recent: bool
    signer_policy_disabled: bool
    no_emergency_exit_in_progress: bool
    no_unresolved_incident: bool
    ownership_correct: bool
    eligibility_permits_withdrawal: bool
    has_unresolved_fee_obligation: bool
    reconciliation_ref: Optional[str] = None


@dataclass(frozen=True, slots=True)
class ReadinessReason:
    condition_code: str
    ok: bool
    current_value: str
    required_value: str
    manual_review: bool = False


@dataclass(frozen=True, slots=True)
class WithdrawalReadinessResult:
    ready: bool
    requires_manual_review: bool
    reasons: tuple[ReadinessReason, ...]


def _b(value: bool) -> str:
    return "true" if value else "false"


def evaluate_withdrawal_readiness(
    inp: WithdrawalReadinessInput,
    *,
    fee_block_policy: FeeBlockPolicy = FeeBlockPolicy.MANUAL_REVIEW,
) -> WithdrawalReadinessResult:
    reasons: list[ReadinessReason] = []

    def cond(code: str, satisfied: bool) -> None:
        reasons.append(ReadinessReason(code, satisfied, _b(satisfied), _b(True)))

    cond("AGENT_HALTED", inp.agent_halted)
    cond("POSITION_FLAT", inp.position_flat)
    cond("NO_ACTIVE_ORDERS", inp.no_active_orders)
    cond("NO_UNKNOWN_ORDERS", inp.no_unknown_orders)
    cond("RECONCILIATION_CLEAN_RECENT", inp.reconciliation_clean_recent)
    cond("SIGNER_POLICY_DISABLED", inp.signer_policy_disabled)
    cond("NO_EMERGENCY_EXIT_IN_PROGRESS", inp.no_emergency_exit_in_progress)
    cond("NO_UNRESOLVED_INCIDENT", inp.no_unresolved_incident)
    cond("OWNERSHIP_CORRECT", inp.ownership_correct)
    cond("ELIGIBILITY_PERMITS_WITHDRAWAL", inp.eligibility_permits_withdrawal)

    # Fee obligation is policy-driven and defaults to fail-safe manual review.
    if inp.has_unresolved_fee_obligation:
        if fee_block_policy is FeeBlockPolicy.ALLOW:
            reasons.append(ReadinessReason("NO_UNRESOLVED_FEE", True, "obligation", "allowed"))
        elif fee_block_policy is FeeBlockPolicy.BLOCK:
            reasons.append(ReadinessReason("NO_UNRESOLVED_FEE", False, "obligation", "settled"))
        else:  # MANUAL_REVIEW (default fail-safe)
            reasons.append(
                ReadinessReason(
                    "NO_UNRESOLVED_FEE", False, "obligation", "manual_review",
                    manual_review=True,
                )
            )
    else:
        reasons.append(ReadinessReason("NO_UNRESOLVED_FEE", True, "none", "none"))

    requires_manual_review = any(r.manual_review for r in reasons)
    ready = all(r.ok for r in reasons)
    return WithdrawalReadinessResult(
        ready=ready, requires_manual_review=requires_manual_review, reasons=tuple(reasons)
    )


def record_readiness(
    session: Session,
    *,
    environment: str,
    live_agent_id: int,
    subaccount_index: int,
    result: WithdrawalReadinessResult,
    evidence_ref: Optional[str],
    now: datetime,
) -> None:
    """Persist each typed reason as an append-only readiness snapshot row."""
    for r in result.reasons:
        session.add(
            WithdrawalReadinessCheck(
                environment=environment,
                live_agent_id=live_agent_id,
                subaccount_index=subaccount_index,
                ready=r.ok,
                condition_code=r.condition_code,
                current_value=r.current_value,
                required_value=r.required_value,
                evidence_ref=evidence_ref,
                checked_at=now,
            )
        )
    session.commit()
