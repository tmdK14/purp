"""Trading overview route for ``/v1/live`` (Plan 7, Phase 3F backend).

One owner-scoped, read-only aggregate per agent: mode, strategy/lifecycle state,
proposal counts, prepared-not-submitted count, risk state, reconciliation
health, and pause/halt state. Open venue orders and positions are reported as
``None`` with ``execution_data_available=False`` because no real venue read data
exists in this non-submitting phase — never fabricated. ``submission_disabled``
is always true.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, select

from app.config import settings
from app.trading.domain.proposal_states import ProposalState
from app.trading.models.proposals import TradeProposal
from app.trading.models.reconciliation import ReconciliationRun
from app.trading.risk.service import evaluate_agent_risk
from app.v1.live.dependencies import LiveAgentContext, live_agent_context

router = APIRouter(prefix="/v1/live", tags=["live-overview"])


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TradingOverviewOut(_Out):
    agent_id: int
    environment: str
    mode: str
    lifecycle_state: str
    proposal_count: int
    approved_count: int
    prepared_not_submitted: int
    open_proposals: int
    risk_decision: str
    risk_summary: str
    reconciliation_health: str
    paused: bool
    halted: bool
    emergency_stop_active: bool
    submission_disabled: bool
    execution_data_available: bool
    open_venue_orders: Optional[int]
    positions: Optional[int]


def _count(session: Session, agent_id: int, states: Optional[list[str]] = None) -> int:
    stmt = select(func.count()).select_from(TradeProposal).where(
        TradeProposal.live_agent_id == agent_id
    )
    if states is not None:
        stmt = stmt.where(TradeProposal.state.in_(states))  # type: ignore[attr-defined]
    return int(session.exec(stmt).one())


@router.get("/agents/{agent_id}/overview", response_model=TradingOverviewOut)
def trading_overview(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> TradingOverviewOut:
    aid = int(ctx.live_agent.id)
    session = ctx.session
    total = _count(session, aid)
    approved = _count(session, aid, [ProposalState.APPROVED.value])
    open_props = _count(
        session, aid, [ProposalState.OPEN.value, ProposalState.PARTIALLY_FILLED.value]
    )
    risk = evaluate_agent_risk(session, ctx.live_agent, settings=settings)
    latest_recon = session.exec(
        select(ReconciliationRun)
        .where(ReconciliationRun.live_agent_id == aid)
        .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
    ).first()
    state = ctx.live_agent.state
    return TradingOverviewOut(
        agent_id=aid,
        environment=ctx.live_agent.environment,
        # Autonomous execution cannot run while submission is disabled.
        mode="MANUAL",
        lifecycle_state=state,
        proposal_count=total,
        approved_count=approved,
        # An approved proposal is prepared-but-not-submitted in this phase.
        prepared_not_submitted=approved,
        open_proposals=open_props,
        risk_decision=risk.decision.value,
        risk_summary=risk.summary,
        reconciliation_health=latest_recon.health if latest_recon else "HEALTHY",
        paused=state in ("PAUSING", "HALTED"),
        halted=state == "HALTED",
        emergency_stop_active=bool(getattr(settings, "emergency_stop_enabled", False)),
        submission_disabled=True,
        # No real venue read data in this non-submitting phase — never fabricated.
        execution_data_available=False,
        open_venue_orders=None,
        positions=None,
    )
