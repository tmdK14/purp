"""Risk routes for ``/v1/live`` (Plan 7, Phase 3C).

Owner-scoped, read-only risk visibility: the current agent risk status (a live
ALLOW/DENY/HALT evaluation with no proposal) and the append-only history of
persisted risk decisions. No route enables submission or bypasses risk.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, select

from app.config import settings
from app.trading.models.risk import RiskDecision
from app.trading.risk.service import evaluate_agent_risk
from app.v1.live.dependencies import (
    LiveAgentContext,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode

router = APIRouter(prefix="/v1/live", tags=["live-risk"])

_MAX_LIMIT = 100


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RiskStatusOut(_Out):
    decision: str
    scope: str
    reason_codes: list[str]
    summary: str
    checks: list[dict]
    emergency_stop_active: bool
    submission_enabled: bool
    reconciliation_health: str


class LiveRiskDecisionOut(_Out):
    risk_decision_id: str
    scope: str
    decision: str
    proposal_id: Optional[str]
    agent_id: Optional[int]
    environment: str
    reason_codes: list[str]
    summary: str
    checks: Optional[list]
    market_snapshot_id: Optional[str]
    reconciliation_run_id: Optional[str]
    created_at: datetime
    expires_at: Optional[datetime]


class RiskDecisionListOut(_Out):
    items: list[LiveRiskDecisionOut]
    total: int
    limit: int
    offset: int


def _bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, _MAX_LIMIT)), max(0, offset)


def _decision_out(r: RiskDecision) -> LiveRiskDecisionOut:
    return LiveRiskDecisionOut(
        risk_decision_id=r.risk_decision_id, scope=r.scope, decision=r.decision,
        proposal_id=r.proposal_id, agent_id=r.agent_id, environment=r.environment,
        reason_codes=list(r.reason_codes or []), summary=r.summary, checks=r.checks,
        market_snapshot_id=r.market_snapshot_id,
        reconciliation_run_id=r.reconciliation_run_id,
        created_at=r.created_at, expires_at=r.expires_at,
    )


@router.get("/agents/{agent_id}/risk/status", response_model=RiskStatusOut)
def risk_status(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> RiskStatusOut:
    from app.trading.risk.service import build_agent_risk_inputs

    inputs = build_agent_risk_inputs(ctx.session, ctx.live_agent, settings=settings)
    result = evaluate_agent_risk(ctx.session, ctx.live_agent, settings=settings)
    return RiskStatusOut(
        decision=result.decision.value, scope=result.scope.value,
        reason_codes=[c.value for c in result.reason_codes], summary=result.summary,
        checks=result.checks_as_list(),
        emergency_stop_active=inputs.emergency_stop_active,
        submission_enabled=inputs.submission_enabled,
        reconciliation_health=inputs.reconciliation_health,
    )


@router.get("/agents/{agent_id}/risk/decisions", response_model=RiskDecisionListOut)
def list_risk_decisions(
    limit: int = Query(default=20),
    offset: int = Query(default=0),
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> RiskDecisionListOut:
    limit, offset = _bounds(limit, offset)
    stmt = select(RiskDecision).where(RiskDecision.live_agent_id == ctx.live_agent.id)
    total = int(ctx.session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = ctx.session.exec(
        stmt.order_by(RiskDecision.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    ).all()
    return RiskDecisionListOut(
        items=[_decision_out(r) for r in rows], total=total, limit=limit, offset=offset
    )


@router.get(
    "/agents/{agent_id}/risk/decisions/{risk_decision_id}",
    response_model=LiveRiskDecisionOut,
)
def get_risk_decision(
    risk_decision_id: str,
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> LiveRiskDecisionOut:
    row = ctx.session.exec(
        select(RiskDecision).where(
            RiskDecision.risk_decision_id == risk_decision_id,
            RiskDecision.live_agent_id == ctx.live_agent.id,
        )
    ).first()
    if row is None:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.AGENT_NOT_FOUND, "risk decision not found")
        )
    return _decision_out(row)
