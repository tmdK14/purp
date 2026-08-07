"""Read-only proposal reconciliation service (Plan 7, Phase 3E).

Builds on the reconciliation contract defined in Phase 3A
(:mod:`app.trading.reconciliation.proposal_contract`). One cycle reads the venue
(via an injected :class:`ProposalReconciler`) for each active proposal, applies
any reconciled state through the gated reconciliation edges, records the detected
mismatches + resulting health as an append-only :class:`ReconciliationRun`, and
never writes to a venue. ``UNKNOWN`` stays ``UNKNOWN`` unless the reconciler
proves otherwise. Nothing here signs or submits.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import blake2b
from typing import Optional

from sqlmodel import Session, select

from app.trading.domain.proposal_states import ProposalState
from app.trading.models.proposals import TradeProposal
from app.trading.models.reconciliation import ReconciliationRun
from app.trading.reconciliation.proposal_contract import (
    ProposalReconciler,
    ProposalReconciliationRequest,
    apply_reconciliation_result,
)

__all__ = ["reconcile_agent", "AGENT_RECON_STATES"]

# The proposal states a reconciliation cycle inspects.
AGENT_RECON_STATES = (
    ProposalState.SUBMITTING.value,
    ProposalState.OPEN.value,
    ProposalState.PARTIALLY_FILLED.value,
    ProposalState.UNKNOWN.value,
    ProposalState.RECONCILING.value,
)

_HEALTHY, _DEGRADED, _STALE, _HALTED = "HEALTHY", "DEGRADED", "STALE", "HALTED"
_NOT_WIRED = "reconciliation_not_wired"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _recon_run_id(*, live_agent_id: int, started_at: datetime) -> str:
    # Each reconciliation cycle is a distinct point-in-time fact (not an
    # idempotent slot), so include entropy to guarantee uniqueness even when two
    # cycles share a wall-clock timestamp. HTTP-level idempotency for the trigger
    # route is handled separately by run_idempotent.
    import os

    seed = f"agent|{live_agent_id}|{started_at.isoformat()}|{os.urandom(8).hex()}".encode()
    return "recon_" + blake2b(seed, digest_size=12).hexdigest()


def reconcile_agent(
    session: Session,
    *,
    live_agent,
    reconciler: ProposalReconciler,
    now: Optional[datetime] = None,
    freshness_budget_s: int = 300,
    correlation_id: str = "",
) -> ReconciliationRun:
    """Run one read-only reconciliation cycle for ``live_agent``.

    Applies reconciled states via the gated edges, records mismatches +
    unresolved items, and persists an append-only :class:`ReconciliationRun`.
    """
    started = now or _now()
    rows = session.exec(
        select(TradeProposal).where(
            TradeProposal.live_agent_id == live_agent.id,
            TradeProposal.state.in_(AGENT_RECON_STATES),  # type: ignore[attr-defined]
        )
    ).all()

    mismatches: list[dict] = []
    unresolved: list[dict] = []
    freshness_ages: list[int] = []
    source_unavailable = 0
    unknown_count = 0

    for proposal in rows:
        local = ProposalState(proposal.state)
        req = ProposalReconciliationRequest(
            client_order_id=proposal.client_order_id,
            venue_order_id=proposal.venue_order_id,
            market=proposal.market,
            market_id=proposal.market_id,
            agent_account_index=getattr(live_agent, "venue_account_index", None),
            local_state=local,
        )
        result = reconciler.reconcile(req)
        if result.freshness_at is not None:
            freshness_ages.append(int((started - _aware(result.freshness_at)).total_seconds()))
        reasons = tuple(result.mismatch_reasons or ())
        if _NOT_WIRED in reasons:
            # No venue data available for this proposal in this phase.
            source_unavailable += 1
            if local is ProposalState.UNKNOWN:
                unknown_count += 1
            continue
        target = result.reconciled_state
        if target != local:
            mismatches.append(
                {
                    "client_order_id": proposal.client_order_id,
                    "local_state": local.value,
                    "reconciled_state": target.value,
                    "reasons": list(reasons),
                    "fill_quantity": str(result.fill_quantity),
                    "remaining_quantity": str(result.remaining_quantity),
                    "venue_order_status": result.venue_order_status,
                }
            )
            try:
                apply_reconciliation_result(session, proposal, result, now=started)
            except Exception as exc:  # fail closed: record, do not crash the cycle
                unresolved.append(
                    {"client_order_id": proposal.client_order_id, "error": type(exc).__name__}
                )
        if ProposalState(proposal.state) is ProposalState.UNKNOWN:
            unknown_count += 1

    # Health: STALE if the source is unavailable or freshness exceeds budget;
    # DEGRADED if mismatches were found; HEALTHY otherwise.
    max_age = max(freshness_ages) if freshness_ages else None
    if source_unavailable and not mismatches:
        health = _STALE
    elif max_age is not None and max_age > freshness_budget_s:
        health = _STALE
    elif mismatches:
        health = _DEGRADED
    else:
        health = _HEALTHY

    completed = _now()
    run = ReconciliationRun(
        recon_run_id=_recon_run_id(live_agent_id=int(live_agent.id), started_at=started),
        scope="AGENT",
        live_agent_id=int(live_agent.id),
        account_index=getattr(live_agent, "venue_account_index", None),
        environment=live_agent.environment,
        health=health,
        started_at=started,
        completed_at=completed,
        orders_checked=len(rows),
        mismatches_count=len(mismatches),
        unknown_count=unknown_count,
        source_freshness={"max_age_seconds": max_age, "source_unavailable": source_unavailable},
        mismatches=mismatches or None,
        unresolved=unresolved or None,
        correlation_id=correlation_id,
        created_at=completed,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run
