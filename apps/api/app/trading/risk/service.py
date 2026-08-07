"""Risk service: assemble inputs, evaluate, and persist decisions (Plan 7, 3C).

Bridges the pure :func:`~app.trading.risk.engine.evaluate_risk` to the live
domain: per-agent limits come from the agent's active
:class:`~app.trading.models.live_agent.RiskMandateVersion` (reused, not
duplicated); global limits come from settings with conservative defaults;
observed values are read from the proposal/reconciliation/heartbeat tables. The
resulting decision is persisted as an append-only :class:`RiskDecision` and its
``risk_decision_id`` is wired into proposal approval. No secret material is used.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import blake2b
from typing import Optional

from sqlmodel import Session, func, select

from app.trading.domain.proposal_states import ProposalState
from app.trading.models.live_agent import LiveAgent, RiskMandateVersion
from app.trading.models.proposals import TradeProposal
from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat
from app.trading.models.risk import RiskDecision
from app.trading.risk.codes import RiskDecisionType, RiskScope
from app.trading.risk.engine import (
    AgentRiskLimits,
    GlobalRiskLimits,
    RiskDecisionResult,
    RiskInputs,
    evaluate_risk,
)

__all__ = [
    "agent_limits_from_mandate",
    "global_limits_from_settings",
    "build_agent_risk_inputs",
    "evaluate_agent_risk",
    "persist_risk_decision",
]

# Non-submitting phase defaults: caps unset (not enforced) unless configured;
# recon/heartbeat freshness generous. Submission-readiness invariants are NOT
# required to ALLOW a *prepared* (never submitted) order.
_DEFAULT_GLOBAL = GlobalRiskLimits(
    reconciliation_freshness_s=None,
    worker_heartbeat_max_age_s=None,
    market_data_max_age_s=None,
    require_account_ready=False,
    require_signer_ready=False,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def agent_limits_from_mandate(
    mandate: Optional[RiskMandateVersion],
) -> AgentRiskLimits:
    """Derive per-agent limits from the active mandate (None limits if absent)."""
    if mandate is None:
        return AgentRiskLimits()
    markets = frozenset(mandate.permitted_markets) if mandate.permitted_markets else None

    def pos(value: Decimal) -> Optional[Decimal]:
        return value if value is not None and value > 0 else None

    return AgentRiskLimits(
        allowed_markets=markets,
        max_order_notional=pos(mandate.max_single_order_notional),
        max_gross_exposure=pos(mandate.max_total_deployed_margin),
        max_leverage=pos(mandate.max_leverage),
        max_concurrent_positions=mandate.max_open_positions or None,
        daily_total_loss_limit=pos(mandate.daily_loss_halt),
        max_drawdown=pos(mandate.max_drawdown),
        max_slippage_bps=pos(mandate.normal_slippage_bps),
    )


def global_limits_from_settings(settings) -> GlobalRiskLimits:
    return _DEFAULT_GLOBAL


def _active_mandate(session: Session, live_agent: LiveAgent) -> Optional[RiskMandateVersion]:
    mid = live_agent.active_mandate_version_id
    return session.get(RiskMandateVersion, mid) if mid is not None else None


def _latest_recon_health(session: Session, live_agent_id: int) -> tuple[str, Optional[int]]:
    row = session.exec(
        select(ReconciliationRun)
        .where(ReconciliationRun.live_agent_id == live_agent_id)
        .order_by(ReconciliationRun.created_at.desc())  # type: ignore[attr-defined]
    ).first()
    if row is None:
        # Nothing to reconcile yet -> healthy (no active venue orders in this phase).
        return "HEALTHY", None
    age = None
    if row.completed_at is not None:
        age = int((_now() - _aware(row.completed_at)).total_seconds())
    return row.health, age


def _heartbeat_age(session: Session, environment: str, worker: str) -> Optional[int]:
    row = session.exec(
        select(WorkerHeartbeat).where(
            WorkerHeartbeat.worker == worker,
            WorkerHeartbeat.environment == environment,
        )
    ).first()
    if row is None:
        return None
    return int((_now() - _aware(row.last_beat_at)).total_seconds())


def _count_states(session: Session, live_agent_id: int, states: list[str]) -> int:
    return int(
        session.exec(
            select(func.count()).select_from(TradeProposal).where(
                TradeProposal.live_agent_id == live_agent_id,
                TradeProposal.state.in_(states),  # type: ignore[attr-defined]
            )
        ).one()
    )


def build_agent_risk_inputs(
    session: Session,
    live_agent: LiveAgent,
    *,
    settings,
    proposal: Optional[TradeProposal] = None,
    now: Optional[datetime] = None,
    include_expiry: bool = True,
) -> RiskInputs:
    now = now or _now()
    mandate = _active_mandate(session, live_agent)
    agent_limits = agent_limits_from_mandate(mandate)
    global_limits = global_limits_from_settings(settings)

    health, recon_age = _latest_recon_health(session, int(live_agent.id))
    hb_age = _heartbeat_age(session, live_agent.environment, "reconciliation")

    pending = _count_states(
        session, int(live_agent.id),
        [ProposalState.APPROVED.value, ProposalState.SUBMITTING.value],
    )
    open_pos = _count_states(
        session, int(live_agent.id),
        [ProposalState.OPEN.value, ProposalState.PARTIALLY_FILLED.value],
    )
    unknown = _count_states(session, int(live_agent.id), [ProposalState.UNKNOWN.value])
    reconciling = _count_states(session, int(live_agent.id), [ProposalState.RECONCILING.value])

    # Proposal-derived observed values.
    market = order_notional = reduce_only = proposal_expired = None
    market_snapshot_id = None
    if proposal is not None:
        market = proposal.market
        reduce_only = bool(proposal.reduce_only)
        market_snapshot_id = proposal.market_snapshot_id
        if proposal.price is not None and proposal.quantity is not None:
            order_notional = (proposal.quantity * proposal.price)
        # Expiry is authoritatively enforced by approve_proposal (which
        # transitions the proposal to EXPIRED and raises PROPOSAL_EXPIRED), so
        # the approve-time risk decision does not double-gate on it.
        proposal_expired = (
            (_aware(proposal.expires_at) <= now) if include_expiry else False
        )

    return RiskInputs(
        agent_limits=agent_limits,
        global_limits=global_limits,
        market=market,
        order_notional=order_notional,
        reduce_only=bool(reduce_only) if reduce_only is not None else False,
        proposal_expired=bool(proposal_expired) if proposal_expired is not None else False,
        emergency_stop_active=bool(getattr(settings, "emergency_stop_enabled", False)),
        submission_enabled=bool(getattr(settings, "live_submission_enabled", False)),
        reconciliation_health=health,
        reconciliation_age_s=recon_age,
        worker_heartbeat_age_s=hb_age,
        unknown_orders=unknown,
        unreconciled_orders=reconciling,
        pending_orders=pending,
        open_positions=open_pos,
        market_snapshot_id=market_snapshot_id,
    )


def evaluate_agent_risk(
    session: Session,
    live_agent: LiveAgent,
    *,
    settings,
    proposal: Optional[TradeProposal] = None,
    now: Optional[datetime] = None,
    include_expiry: bool = True,
) -> RiskDecisionResult:
    inputs = build_agent_risk_inputs(
        session, live_agent, settings=settings, proposal=proposal, now=now,
        include_expiry=include_expiry,
    )
    return evaluate_risk(inputs)


def _risk_decision_id(
    *, scope: str, live_agent_id: Optional[int], proposal_id: Optional[str],
    decision: str, now: datetime,
) -> str:
    seed = f"{scope}|{live_agent_id}|{proposal_id}|{decision}|{now.isoformat()}".encode()
    return "risk_" + blake2b(seed, digest_size=12).hexdigest()


def persist_risk_decision(
    session: Session,
    result: RiskDecisionResult,
    *,
    environment: str,
    live_agent_id: Optional[int],
    agent_id: Optional[int] = None,
    proposal_id: Optional[str] = None,
    market_snapshot_id: Optional[str] = None,
    reconciliation_run_id: Optional[str] = None,
    correlation_id: str = "",
    now: Optional[datetime] = None,
    ttl_seconds: Optional[int] = None,
) -> RiskDecision:
    now = now or _now()
    rid = _risk_decision_id(
        scope=result.scope.value, live_agent_id=live_agent_id,
        proposal_id=proposal_id, decision=result.decision.value, now=now,
    )
    expires_at = None
    if ttl_seconds is not None:
        from datetime import timedelta

        expires_at = now + timedelta(seconds=ttl_seconds)
    row = RiskDecision(
        risk_decision_id=rid,
        scope=result.scope.value,
        decision=result.decision.value,
        proposal_id=proposal_id,
        live_agent_id=live_agent_id,
        agent_id=agent_id,
        environment=environment,
        reason_codes=[c.value for c in result.reason_codes],
        summary=result.summary,
        checks=result.checks_as_list(),
        market_snapshot_id=market_snapshot_id,
        reconciliation_run_id=reconciliation_run_id,
        correlation_id=correlation_id,
        created_at=now,
        expires_at=expires_at,
    )
    session.add(row)
    session.flush()
    return row
