"""Startup recovery for trade proposals (Plan 7, Phase 3A).

On process start the proposal store may hold rows left in non-terminal states by
a previous run. Recovery brings them to a safe, honest state without ever
creating a duplicate order and without ever auto-submitting while global
submission is disabled:

* ``PROPOSED``   — safe to restore (marked ``EXPIRED`` if past its expiry).
* ``APPROVED``   — safe to restore, but never auto-submitted (marked ``EXPIRED``
  if past its expiry).
* ``SUBMITTING`` — the true venue state cannot be proven while submission is
  disabled, so it is moved to ``UNKNOWN`` for later read-only reconciliation
  (never a blind submit retry).
* ``UNKNOWN``    — left as-is; never a blind submit retry.
* ``RECONCILING``— left as-is; read-only reconciliation continues.

No floating-point value is used.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlmodel import Session, select

from app.trading.domain.proposal_states import ProposalState
from app.trading.execution.proposal_service import (
    ActorType,
    _apply_transition,
    _is_expired,
)
from app.trading.models.proposals import TradeProposal

__all__ = ["ProposalRecoveryReport", "recover_proposals"]


@dataclass(frozen=True, slots=True)
class ProposalRecoveryReport:
    scanned: int = 0
    proposed_restored: int = 0
    approved_restored: int = 0
    expired: int = 0
    submitting_to_unknown: int = 0
    unknown_preserved: int = 0
    reconciling_preserved: int = 0


def recover_proposals(
    session: Session,
    *,
    submission_enabled: bool,
    now: datetime | None = None,
) -> ProposalRecoveryReport:
    """Bring non-terminal proposals to a safe state. Creates no new rows."""
    ts = now or datetime.now(timezone.utc)
    non_terminal = [
        ProposalState.PROPOSED.value,
        ProposalState.APPROVED.value,
        ProposalState.SUBMITTING.value,
        ProposalState.UNKNOWN.value,
        ProposalState.RECONCILING.value,
    ]
    rows = session.exec(
        select(TradeProposal).where(
            TradeProposal.state.in_(non_terminal)  # type: ignore[attr-defined]
        )
    ).all()

    scanned = len(rows)
    proposed_restored = approved_restored = expired = 0
    submitting_to_unknown = unknown_preserved = reconciling_preserved = 0
    changed = False

    for proposal in rows:
        state = ProposalState(proposal.state)
        if state in (ProposalState.PROPOSED, ProposalState.APPROVED):
            if _is_expired(proposal, ts):
                _apply_transition(
                    session,
                    proposal,
                    ProposalState.EXPIRED,
                    actor_type=ActorType.SYSTEM,
                    actor_id=None,
                    reason_code="recovery_expiry",
                    idempotency_key=None,
                    now=ts,
                )
                expired += 1
                changed = True
            elif state is ProposalState.PROPOSED:
                proposed_restored += 1
            else:
                approved_restored += 1
        elif state is ProposalState.SUBMITTING:
            # Submission is disabled: we cannot prove the venue state, so we can
            # never assume it was placed. Move to UNKNOWN for reconciliation.
            _apply_transition(
                session,
                proposal,
                ProposalState.UNKNOWN,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                reason_code="recovery_submitting_unproven",
                idempotency_key=None,
                now=ts,
            )
            submitting_to_unknown += 1
            changed = True
        elif state is ProposalState.UNKNOWN:
            unknown_preserved += 1
        elif state is ProposalState.RECONCILING:
            reconciling_preserved += 1

    if changed:
        session.commit()

    return ProposalRecoveryReport(
        scanned=scanned,
        proposed_restored=proposed_restored,
        approved_restored=approved_restored,
        expired=expired,
        submitting_to_unknown=submitting_to_unknown,
        unknown_preserved=unknown_preserved,
        reconciling_preserved=reconciling_preserved,
    )
