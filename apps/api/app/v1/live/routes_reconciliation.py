"""Reconciliation routes for ``/v1/live`` (Plan 7, Phase 3E).

Owner-scoped, read-only reconciliation visibility + an explicit trigger for a
single read-only cycle. The reconciler is injected (default is the fail-closed
:class:`ReadOnlyProposalReconciler`; tests inject a synthetic one). No route
writes to a venue or enables submission.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, select

from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat
from app.trading.reconciliation.proposal_contract import (
    ProposalReconciler,
    ReadOnlyProposalReconciler,
)
from app.trading.reconciliation.proposal_recon_service import reconcile_agent
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent

router = APIRouter(prefix="/v1/live", tags=["live-reconciliation"])

_MAX_LIMIT = 100


def provide_proposal_reconciler() -> ProposalReconciler:
    """Default read-only reconciler (fails soft: echoes local state, not wired)."""
    return ReadOnlyProposalReconciler()


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReconRunOut(_Out):
    recon_run_id: str
    scope: str
    environment: str
    health: str
    started_at: datetime
    completed_at: Optional[datetime]
    orders_checked: int
    mismatches_count: int
    unknown_count: int
    source_freshness: Optional[dict]
    created_at: datetime


class ReconRunDetailOut(ReconRunOut):
    mismatches: Optional[list]
    unresolved: Optional[list]


class ReconRunListOut(_Out):
    items: list[ReconRunOut]
    total: int
    limit: int
    offset: int


class ReconHealthOut(_Out):
    health: str
    last_reconciliation_at: Optional[datetime]
    orders_checked: int
    mismatches_count: int
    unknown_count: int
    worker_status: Optional[str]
    worker_last_beat_at: Optional[datetime]
    worker_heartbeat_age_seconds: Optional[int]


def _bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, _MAX_LIMIT)), max(0, offset)


def _run_out(r: ReconciliationRun) -> ReconRunOut:
    return ReconRunOut(
        recon_run_id=r.recon_run_id, scope=r.scope, environment=r.environment,
        health=r.health, started_at=r.started_at, completed_at=r.completed_at,
        orders_checked=r.orders_checked, mismatches_count=r.mismatches_count,
        unknown_count=r.unknown_count, source_freshness=r.source_freshness,
        created_at=r.created_at,
    )


@router.get("/agents/{agent_id}/reconciliation/runs", response_model=ReconRunListOut)
def list_recon_runs(
    limit: int = Query(default=20),
    offset: int = Query(default=0),
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> ReconRunListOut:
    limit, offset = _bounds(limit, offset)
    stmt = select(ReconciliationRun).where(
        ReconciliationRun.live_agent_id == ctx.live_agent.id
    )
    total = int(ctx.session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = ctx.session.exec(
        stmt.order_by(ReconciliationRun.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    ).all()
    return ReconRunListOut(
        items=[_run_out(r) for r in rows], total=total, limit=limit, offset=offset
    )


@router.get(
    "/agents/{agent_id}/reconciliation/runs/{recon_run_id}",
    response_model=ReconRunDetailOut,
)
def get_recon_run(
    recon_run_id: str,
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> ReconRunDetailOut:
    r = ctx.session.exec(
        select(ReconciliationRun).where(
            ReconciliationRun.recon_run_id == recon_run_id,
            ReconciliationRun.live_agent_id == ctx.live_agent.id,
        )
    ).first()
    if r is None:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.AGENT_NOT_FOUND, "reconciliation run not found")
        )
    return ReconRunDetailOut(
        **_run_out(r).model_dump(), mismatches=r.mismatches, unresolved=r.unresolved
    )


@router.get("/agents/{agent_id}/reconciliation/health", response_model=ReconHealthOut)
def recon_health(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> ReconHealthOut:
    latest = ctx.session.exec(
        select(ReconciliationRun)
        .where(ReconciliationRun.live_agent_id == ctx.live_agent.id)
        .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
    ).first()
    hb = ctx.session.exec(
        select(WorkerHeartbeat).where(
            WorkerHeartbeat.worker == "reconciliation",
            WorkerHeartbeat.environment == ctx.live_agent.environment,
        )
    ).first()
    now = datetime.now(timezone.utc)
    hb_age = None
    if hb is not None:
        beat = hb.last_beat_at if hb.last_beat_at.tzinfo else hb.last_beat_at.replace(tzinfo=timezone.utc)
        hb_age = int((now - beat).total_seconds())
    return ReconHealthOut(
        health=latest.health if latest else "HEALTHY",
        last_reconciliation_at=latest.completed_at if latest else None,
        orders_checked=latest.orders_checked if latest else 0,
        mismatches_count=latest.mismatches_count if latest else 0,
        unknown_count=latest.unknown_count if latest else 0,
        worker_status=hb.status if hb else None,
        worker_last_beat_at=hb.last_beat_at if hb else None,
        worker_heartbeat_age_seconds=hb_age,
    )


@router.post("/agents/{agent_id}/reconciliation/run", response_model=ReconRunDetailOut)
def trigger_reconciliation(
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
    reconciler: ProposalReconciler = Depends(provide_proposal_reconciler),
) -> ReconRunDetailOut:
    now = datetime.now(timezone.utc)
    try:
        def execute() -> CommandResult:
            run = reconcile_agent(
                ctx.session, live_agent=ctx.live_agent, reconciler=reconciler, now=now
            )
            body = ReconRunDetailOut(
                **_run_out(run).model_dump(), mismatches=run.mismatches,
                unresolved=run.unresolved,
            ).model_dump(mode="json")
            return CommandResult(
                status=200, body=body, domain_key=run.recon_run_id,
                operation_reference=f"recon_run:{run.recon_run_id}",
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="reconcile_agent",
            key=key, payload={"agent_id": ctx.live_agent.id}, execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
    except LiveApiError as e:
        raise to_http_exception(e)
    return ReconRunDetailOut(**data)
