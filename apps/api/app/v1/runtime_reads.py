"""Runtime read surface (Plan 7): own-agent activity + reconciliation health.

Thin, runtime-credential-authenticated reads that reuse the existing domain
models and mirror the owner-surface queries (``routes_portfolio.portfolio_activity``
and ``routes_reconciliation.recon_health``), scoped strictly to the one agent the
credential is bound to. Read-only: nothing here mutates state or reaches another
agent, a wallet session, funding, or reconciliation control.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Session, select

from app.models import AgentActivityEvent  # noqa: F401  (kept for future kinds)
from app.trading.models.proposals import TradeProposal
from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat
from app.trading.models.risk import RiskDecision

from .models import V1AgentDecision
from .runtime_auth import RuntimePrincipal
from .runtime_proposals import resolve_live_agent
from .runtime_read_schemas import (
    RuntimeActivityItem,
    RuntimeActivityOut,
    RuntimeReconciliationOut,
)

_MAX_ACTIVITY = 100


def _aware(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def read_runtime_activity(
    session: Session, principal: RuntimePrincipal, *, limit: int = 50
) -> RuntimeActivityOut:
    """Merge the agent's own decisions, proposals, risk verdicts, and
    reconciliation runs into one recent-first feed (approximate ordering,
    mirroring the owner portfolio-activity aggregation)."""
    live_agent = resolve_live_agent(session, principal)
    limit = max(1, min(limit, _MAX_ACTIVITY))
    now = datetime.now(timezone.utc)
    items: list[RuntimeActivityItem] = []

    for d in session.exec(
        select(V1AgentDecision)
        .where(V1AgentDecision.agent_id == live_agent.agent_id)
        .order_by(V1AgentDecision.created_at.desc())  # type: ignore[attr-defined]
        .limit(limit)
    ).all():
        items.append(
            RuntimeActivityItem(
                id=f"decision:{d.id}",
                kind="decision",
                timestamp=d.created_at,
                reference_id=str(d.id),
                status=d.decision_type,
                note=d.summary or None,
            )
        )

    for p in session.exec(
        select(TradeProposal)
        .where(TradeProposal.live_agent_id == live_agent.id)
        .order_by(TradeProposal.created_at.desc())  # type: ignore[attr-defined]
        .limit(limit)
    ).all():
        items.append(
            RuntimeActivityItem(
                id=f"proposal:{p.id}",
                kind="proposal",
                timestamp=p.created_at,
                reference_id=p.proposal_id,
                status=p.state,
                note=p.rationale or None,
            )
        )

    for r in session.exec(
        select(RiskDecision)
        .where(RiskDecision.live_agent_id == live_agent.id)
        .order_by(RiskDecision.created_at.desc())  # type: ignore[attr-defined]
        .limit(limit)
    ).all():
        items.append(
            RuntimeActivityItem(
                id=f"risk:{r.id}",
                kind="risk",
                timestamp=r.created_at,
                reference_id=r.risk_decision_id,
                status=r.decision,
                note=r.summary or None,
            )
        )

    for run in session.exec(
        select(ReconciliationRun)
        .where(ReconciliationRun.live_agent_id == live_agent.id)
        .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
        .limit(limit)
    ).all():
        items.append(
            RuntimeActivityItem(
                id=f"reconciliation:{run.id}",
                kind="reconciliation",
                timestamp=run.created_at,
                reference_id=run.recon_run_id,
                status=run.health,
                note=None,
            )
        )

    items.sort(key=lambda i: _aware(i.timestamp), reverse=True)
    return RuntimeActivityOut(generated_at=now, items=items[:limit], limit=limit)


def read_runtime_reconciliation(
    session: Session, principal: RuntimePrincipal
) -> RuntimeReconciliationOut:
    """The latest reconciliation health for the agent's own live account, plus
    the reconciliation worker's liveness (mirrors ``recon_health``)."""
    live_agent = resolve_live_agent(session, principal)
    now = datetime.now(timezone.utc)

    latest = session.exec(
        select(ReconciliationRun)
        .where(ReconciliationRun.live_agent_id == live_agent.id)
        .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
    ).first()

    heartbeat = session.exec(
        select(WorkerHeartbeat).where(
            WorkerHeartbeat.worker == "reconciliation",
            WorkerHeartbeat.environment == live_agent.environment,
        )
    ).first()

    worker_age: Optional[float] = None
    if heartbeat is not None and heartbeat.last_beat_at is not None:
        worker_age = (now - _aware(heartbeat.last_beat_at)).total_seconds()

    return RuntimeReconciliationOut(
        health=latest.health if latest is not None else None,
        last_reconciliation_at=latest.created_at if latest is not None else None,
        orders_checked=latest.orders_checked if latest is not None else 0,
        mismatches_count=latest.mismatches_count if latest is not None else 0,
        unknown_count=latest.unknown_count if latest is not None else 0,
        worker_status=heartbeat.status if heartbeat is not None else None,
        worker_last_beat_at=heartbeat.last_beat_at if heartbeat is not None else None,
        worker_heartbeat_age_seconds=worker_age,
    )
