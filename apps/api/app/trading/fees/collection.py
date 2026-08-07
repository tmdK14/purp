"""Fee-collection safety evaluation (Plan 4).

Plan 4 performs NO real collection: there is no approved collection mechanism
(see docs/live-trading/plan4-fee-collection-decision-report.md), so every
obligation stays ``ACCRUED_UNPAID``. This module only evaluates whether a
collection *would* be safe and records an append-only attempt with the outcome.
It never transfers collateral and never uses the trading signer.

Collection is subordinate to emergency handling, reconciliation, risk reduction,
and withdrawal-readiness. It is forbidden while: an order is UNKNOWN;
reconciliation is dirty/stale; an emergency exit is active/incomplete; position
or balance state is uncertain; margin safety would drop below the required
buffer; the obligation is disputed/corrected; or the mechanism lacks current
authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.fees import FeeCollectionAttempt, FeeEvent


@dataclass(frozen=True, slots=True)
class CollectionSafetyInput:
    unknown_order_present: bool
    reconciliation_dirty_or_stale: bool
    emergency_exit_active: bool
    position_or_balance_uncertain: bool
    margin_buffer_would_break: bool
    obligation_disputed: bool
    mechanism_authorized: bool  # False until an approved mechanism exists


@dataclass(frozen=True, slots=True)
class CollectionDecision:
    outcome: str  # DEFERRED_UNSAFE | DEFERRED_NO_MECHANISM | BLOCKED | SETTLED
    reason: Optional[str]


def evaluate_collection_safety(inp: CollectionSafetyInput) -> CollectionDecision:
    # Safety blockers first — these BLOCK collection regardless of mechanism.
    if inp.unknown_order_present:
        return CollectionDecision("BLOCKED", "UNKNOWN_ORDER_OUTSTANDING")
    if inp.reconciliation_dirty_or_stale:
        return CollectionDecision("BLOCKED", "RECONCILIATION_DIRTY_OR_STALE")
    if inp.emergency_exit_active:
        return CollectionDecision("BLOCKED", "EMERGENCY_EXIT_ACTIVE")
    if inp.position_or_balance_uncertain:
        return CollectionDecision("BLOCKED", "STATE_UNCERTAIN")
    if inp.margin_buffer_would_break:
        return CollectionDecision("DEFERRED_UNSAFE", "MARGIN_BUFFER")
    if inp.obligation_disputed:
        return CollectionDecision("BLOCKED", "OBLIGATION_DISPUTED")
    # Safe, but there is no approved collection mechanism in Plan 4.
    if not inp.mechanism_authorized:
        return CollectionDecision("DEFERRED_NO_MECHANISM", "NO_APPROVED_MECHANISM")
    # An approved mechanism would settle here; Plan 4 never reaches this branch.
    return CollectionDecision("SETTLED", None)


def record_collection_attempt(
    session: Session,
    *,
    fee_event: FeeEvent,
    decision: CollectionDecision,
    now: datetime,
) -> FeeCollectionAttempt:
    prev = session.exec(
        select(FeeCollectionAttempt).where(
            FeeCollectionAttempt.fee_event_id == fee_event.id
        )
    ).all()
    attempt = FeeCollectionAttempt(
        environment=fee_event.environment, fee_event_id=fee_event.id,
        attempt_no=len(prev) + 1, outcome=decision.outcome,
        safety_reason=decision.reason, mechanism=None, created_at=now,
    )
    session.add(attempt)
    session.commit()
    session.refresh(attempt)
    return attempt
