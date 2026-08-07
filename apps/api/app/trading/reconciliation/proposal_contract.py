"""Read-only proposal reconciliation contract (Plan 7 — defined in 3A for 3E).

This module fixes the *interface* between the proposal state machine and the
periodic reconciliation loop that Phase 3E will implement, so 3A does not need
refactoring later. It is deliberately read-only: nothing here signs or submits
anything. A reconciler observes the venue (via the existing read gateway in a
future phase) and reports what the true state should be; applying that result
goes back through the proposal state machine's reconciliation edges.

No floating-point value is used; quantities are :class:`~decimal.Decimal`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Optional, Protocol

from app.trading.domain.proposal_states import (
    RECONCILING_RESOLUTIONS,
    ProposalState,
)

__all__ = [
    "ProposalReconciliationRequest",
    "ProposalReconciliationResult",
    "ProposalReconciler",
    "ReadOnlyProposalReconciler",
    "apply_reconciliation_result",
]


@dataclass(frozen=True, slots=True)
class ProposalReconciliationRequest:
    """Everything a reconciler needs to re-derive a proposal's true state."""

    client_order_id: str
    venue_order_id: Optional[str]
    market: str
    market_id: int
    agent_account_index: Optional[int]
    local_state: ProposalState


@dataclass(frozen=True, slots=True)
class ProposalReconciliationResult:
    """The reconciled view of a proposal against the venue (read-only)."""

    reconciled_state: ProposalState
    fill_quantity: Decimal
    remaining_quantity: Decimal
    venue_order_status: Optional[str]
    mismatch_reasons: tuple[str, ...] = field(default_factory=tuple)
    freshness_at: Optional[datetime] = None


class ProposalReconciler(Protocol):
    """A read-only reconciler. Phase 3E supplies a venue-backed implementation."""

    def reconcile(
        self, request: ProposalReconciliationRequest
    ) -> ProposalReconciliationResult: ...


class ReadOnlyProposalReconciler:
    """A safe, non-venue placeholder used until Phase 3E wires the read gateway.

    It never contacts a venue and never mutates anything: it echoes the local
    state back with an explicit ``reconciliation_not_wired`` mismatch note, so
    callers can integrate against the contract now without any submission or
    network dependency.
    """

    def reconcile(
        self, request: ProposalReconciliationRequest
    ) -> ProposalReconciliationResult:
        from datetime import timezone

        return ProposalReconciliationResult(
            reconciled_state=request.local_state,
            fill_quantity=Decimal(0),
            remaining_quantity=Decimal(0),
            venue_order_status=None,
            mismatch_reasons=("reconciliation_not_wired",),
            freshness_at=datetime.now(timezone.utc),
        )


def apply_reconciliation_result(
    session,
    proposal,
    result: ProposalReconciliationResult,
    *,
    now: datetime,
    actor_id: Optional[str] = None,
) -> None:
    """Apply a reconciled state to a proposal via the reconciliation edges.

    A no-op when the reconciled state equals the current state. Only the
    reconciliation-resolution targets are permitted; anything else fails closed
    through the proposal state machine.
    """
    from app.trading.execution.proposal_service import ActorType, _apply_transition

    current = ProposalState(proposal.state)
    target = result.reconciled_state
    if target == current:
        return
    if current is not ProposalState.RECONCILING:
        # Enter reconciliation first (gated edge) so the audit trail is explicit.
        _apply_transition(
            session,
            proposal,
            ProposalState.RECONCILING,
            actor_type=ActorType.RECONCILER,
            actor_id=actor_id,
            reason_code="reconcile_enter",
            idempotency_key=None,
            now=now,
            via_reconciliation=True,
        )
    if target is ProposalState.RECONCILING:
        session.commit()
        return
    if target not in RECONCILING_RESOLUTIONS:
        # Fail closed: never resolve into a non-resolution state.
        from app.trading.domain.proposal_states import InvalidProposalTransition

        raise InvalidProposalTransition(
            ProposalState.RECONCILING,
            target,
            detail="not a permitted reconciliation resolution",
        )
    _apply_transition(
        session,
        proposal,
        target,
        actor_type=ActorType.RECONCILER,
        actor_id=actor_id,
        reason_code="reconcile_resolve",
        idempotency_key=None,
        now=now,
        via_reconciliation=True,
    )
    session.commit()
