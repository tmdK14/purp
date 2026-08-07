"""Admin-only, read-only, paginated inspection endpoints (Plan 7 Phase 2).

Every endpoint requires an admin principal (machine or human) via
``require_admin_principal`` — a non-admin never reaches the handler. Responses
are typed and sanitized: no secret material, no private keys, no signatures, no
signer token, no KEK; wallet addresses are masked by default. Subsystems that do
not yet exist in this phase return an explicit "Not available in the current
phase" marker rather than fabricated data.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlmodel import Session, func, select

from ..database import get_session
from ..models import AuditEvent, StrategyAgent
from ..onboarding.service import mask_address
from ..trading.domain.lifecycle_mapping import normalize_lifecycle
from ..trading.models.live_agent import LiveAgent
from .admin_auth import AdminPrincipal, require_admin_principal
from .models import AgentPrivyWallet, User

admin_read_router = APIRouter(prefix="/v1/admin", tags=["admin-read"])

_MAX_LIMIT = 200
_NOT_AVAILABLE = "Not available in the current phase"


class Page(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int


def _bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, _MAX_LIMIT)), max(0, offset)


def _count(session: Session, model) -> int:
    return int(session.exec(select(func.count()).select_from(model)).one())


# --------------------------------------------------------------------------- #
# Principals / users / service principals
# --------------------------------------------------------------------------- #
class PrincipalOut(BaseModel):
    id: int
    principal_type: str
    is_service_principal: bool
    service_label: str
    service_environment: str
    wallet_masked: str


@admin_read_router.get("/principals", response_model=Page)
def list_principals(
    principal_type: Optional[str] = Query(default=None, pattern="^(HUMAN|SERVICE)$"),
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    limit, offset = _bounds(limit, offset)
    stmt = select(User)
    if principal_type:
        stmt = stmt.where(User.principal_type == principal_type)
    total = int(session.exec(
        select(func.count()).select_from(stmt.subquery())
    ).one())
    rows = session.exec(stmt.order_by(User.id).offset(offset).limit(limit)).all()
    items = [
        PrincipalOut(
            id=u.id,
            principal_type=getattr(u, "principal_type", "HUMAN"),
            is_service_principal=bool(getattr(u, "is_service_principal", False)),
            service_label=getattr(u, "service_label", "") or "",
            service_environment=getattr(u, "service_environment", "") or "",
            wallet_masked=mask_address(u.wallet_address),
        ).model_dump()
        for u in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


# --------------------------------------------------------------------------- #
# Wallet bindings / ownership type
# --------------------------------------------------------------------------- #
class WalletOut(BaseModel):
    id: int
    ownership_type: str
    wallet_masked: str
    environment: str
    status: str
    has_privy_user: bool
    agent_id: Optional[int]
    authorization_key_fingerprint: Optional[str]


@admin_read_router.get("/wallets", response_model=Page)
def list_wallets(
    ownership_type: Optional[str] = Query(
        default=None, pattern="^(USER_CONTROLLED|APPLICATION_CONTROLLED)$"
    ),
    environment: Optional[str] = Query(default=None, pattern="^(testnet|mainnet)$"),
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    limit, offset = _bounds(limit, offset)
    stmt = select(AgentPrivyWallet)
    if ownership_type:
        stmt = stmt.where(AgentPrivyWallet.ownership_type == ownership_type)
    if environment:
        stmt = stmt.where(AgentPrivyWallet.environment == environment)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = session.exec(
        stmt.order_by(AgentPrivyWallet.id).offset(offset).limit(limit)
    ).all()
    items = [
        WalletOut(
            id=w.id,
            ownership_type=getattr(w, "ownership_type", "USER_CONTROLLED"),
            wallet_masked=mask_address(w.wallet_address),
            environment=w.environment,
            status=w.status,
            has_privy_user=getattr(w, "privy_user_id", None) is not None,
            agent_id=getattr(w, "agent_id", None),
            # A fingerprint is a non-reversible hash, never the key itself.
            authorization_key_fingerprint=getattr(
                w, "authorization_key_fingerprint", None
            ),
        ).model_dump()
        for w in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


# --------------------------------------------------------------------------- #
# Agents + normalized lifecycle + visibility
# --------------------------------------------------------------------------- #
class AdminAgentOut(BaseModel):
    id: int
    name: str
    ticker: str
    visibility: str
    marketplace_status: str
    lifecycle: str
    lifecycle_blocker: Optional[str]
    environment: Optional[str]
    account_index: Optional[int]
    api_key_index: Optional[int]
    registration_state: str
    collateral_readiness: str
    execution_enabled: bool


@admin_read_router.get("/agents", response_model=Page)
def list_agents(
    visibility: Optional[str] = Query(
        default=None, pattern="^(public|private|unlisted)$"
    ),
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    limit, offset = _bounds(limit, offset)
    stmt = select(StrategyAgent)
    if visibility:
        stmt = stmt.where(StrategyAgent.visibility == visibility)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = session.exec(
        stmt.order_by(StrategyAgent.id).offset(offset).limit(limit)
    ).all()
    items: list[dict] = []
    for a in rows:
        live = session.exec(
            select(LiveAgent).where(LiveAgent.agent_id == a.id)
        ).first()
        live_state = live.state if live is not None else None
        norm = normalize_lifecycle(agent_status=a.status, live_state=live_state)
        items.append(
            AdminAgentOut(
                id=a.id,
                name=a.name,
                ticker=a.ticker,
                visibility=a.visibility,
                marketplace_status=a.status,
                lifecycle=norm.lifecycle,
                lifecycle_blocker=norm.blocker,
                environment=(live.environment if live else None),
                account_index=(live.venue_account_index if live else None),
                api_key_index=(live.venue_api_key_index if live else None),
                # Registration + collateral readiness come from Phase 5 onboarding;
                # not yet wired -> honest unavailable rather than a fabricated value.
                registration_state=_NOT_AVAILABLE,
                collateral_readiness=_NOT_AVAILABLE,
                execution_enabled=norm.execution_enabled,
            ).model_dump()
        )
    return Page(items=items, total=total, limit=limit, offset=offset)


# --------------------------------------------------------------------------- #
# Sanitized audit events
# --------------------------------------------------------------------------- #
class AuditOut(BaseModel):
    id: int
    action: str
    resource_type: str
    resource_id: str
    actor_masked: str
    created_at: Optional[str]


@admin_read_router.get("/audit-events", response_model=Page)
def list_audit_events(
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    limit, offset = _bounds(limit, offset)
    total = _count(session, AuditEvent)
    rows = session.exec(
        select(AuditEvent).order_by(AuditEvent.id.desc()).offset(offset).limit(limit)
    ).all()
    items = [
        AuditOut(
            id=e.id,
            action=e.action,
            resource_type=e.resource_type,
            resource_id=str(getattr(e, "resource_id", "") or ""),
            # Actor is a wallet address / label — mask it; never expose before/after
            # payloads here (they may contain user data).
            actor_masked=mask_address(getattr(e, "actor_id", "")),
            created_at=str(getattr(e, "created_at", "") or ""),
        ).model_dump()
        for e in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


# --------------------------------------------------------------------------- #
# Trade proposals (Plan 7 Phase 3A) — admin visibility, masked, paginated
# --------------------------------------------------------------------------- #
class AdminProposalOut(BaseModel):
    id: int
    proposal_id: str
    live_agent_id: int
    agent_id: int
    environment: str
    market: str
    side: str
    order_type: str
    state: str
    approval_mode: str
    submission_disabled: bool
    client_order_id: str
    created_at: str
    expires_at: str


@admin_read_router.get("/proposals", response_model=Page)
def list_proposals_admin(
    agent_id: Optional[int] = Query(default=None),
    state: Optional[str] = Query(default=None),
    environment: Optional[str] = Query(default=None, pattern="^(testnet|mainnet)$"),
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    from ..trading.models.proposals import TradeProposal

    limit, offset = _bounds(limit, offset)
    stmt = select(TradeProposal)
    if agent_id is not None:
        stmt = stmt.where(TradeProposal.live_agent_id == agent_id)
    if state:
        stmt = stmt.where(TradeProposal.state == state)
    if environment:
        stmt = stmt.where(TradeProposal.environment == environment)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = session.exec(
        stmt.order_by(TradeProposal.id.desc()).offset(offset).limit(limit)
    ).all()
    # Sanitized: no idempotency_key, canonical_payload_hash, rationale, or
    # prepared-preview payload is exposed here.
    items = [
        AdminProposalOut(
            id=p.id,
            proposal_id=p.proposal_id,
            live_agent_id=p.live_agent_id,
            agent_id=p.agent_id,
            environment=p.environment,
            market=p.market,
            side=p.side,
            order_type=p.order_type,
            state=p.state,
            approval_mode=p.approval_mode,
            submission_disabled=True,
            client_order_id=p.client_order_id,
            created_at=str(p.created_at or ""),
            expires_at=str(p.expires_at or ""),
        ).model_dump()
        for p in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


# --------------------------------------------------------------------------- #
# Risk decisions + reconciliation (Plan 7 Phase 3C/3E) — admin global views
# --------------------------------------------------------------------------- #
@admin_read_router.get("/risk/decisions", response_model=Page)
def list_risk_decisions_admin(
    agent_id: Optional[int] = Query(default=None),
    decision: Optional[str] = Query(default=None, pattern="^(ALLOW|DENY|HALT)$"),
    environment: Optional[str] = Query(default=None, pattern="^(testnet|mainnet)$"),
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    from ..trading.models.risk import RiskDecision

    limit, offset = _bounds(limit, offset)
    stmt = select(RiskDecision)
    if agent_id is not None:
        stmt = stmt.where(RiskDecision.live_agent_id == agent_id)
    if decision:
        stmt = stmt.where(RiskDecision.decision == decision)
    if environment:
        stmt = stmt.where(RiskDecision.environment == environment)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = session.exec(
        stmt.order_by(RiskDecision.id.desc()).offset(offset).limit(limit)
    ).all()
    items = [
        {
            "risk_decision_id": r.risk_decision_id, "scope": r.scope,
            "decision": r.decision, "proposal_id": r.proposal_id,
            "live_agent_id": r.live_agent_id, "environment": r.environment,
            "reason_codes": list(r.reason_codes or []), "summary": r.summary,
            "created_at": str(r.created_at or ""),
        }
        for r in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


@admin_read_router.get("/reconciliation/runs", response_model=Page)
def list_recon_runs_admin(
    agent_id: Optional[int] = Query(default=None),
    health: Optional[str] = Query(default=None, pattern="^(HEALTHY|DEGRADED|STALE|HALTED)$"),
    environment: Optional[str] = Query(default=None, pattern="^(testnet|mainnet)$"),
    limit: int = 50,
    offset: int = 0,
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> Page:
    from ..trading.models.reconciliation import ReconciliationRun

    limit, offset = _bounds(limit, offset)
    stmt = select(ReconciliationRun)
    if agent_id is not None:
        stmt = stmt.where(ReconciliationRun.live_agent_id == agent_id)
    if health:
        stmt = stmt.where(ReconciliationRun.health == health)
    if environment:
        stmt = stmt.where(ReconciliationRun.environment == environment)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = session.exec(
        stmt.order_by(ReconciliationRun.id.desc()).offset(offset).limit(limit)
    ).all()
    items = [
        {
            "recon_run_id": r.recon_run_id, "scope": r.scope,
            "live_agent_id": r.live_agent_id, "environment": r.environment,
            "health": r.health, "orders_checked": r.orders_checked,
            "mismatches_count": r.mismatches_count, "unknown_count": r.unknown_count,
            "completed_at": str(r.completed_at or ""), "created_at": str(r.created_at or ""),
        }
        for r in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


class GlobalRiskStatusOut(BaseModel):
    emergency_stop_active: bool
    submission_enabled: bool
    unknown_proposals: int
    reconciling_proposals: int
    degraded_agents: int
    stale_agents: int


@admin_read_router.get("/risk/status", response_model=GlobalRiskStatusOut)
def global_risk_status(
    environment: Optional[str] = Query(default=None, pattern="^(testnet|mainnet)$"),
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> GlobalRiskStatusOut:
    from ..config import settings as _settings
    from ..trading.models.proposals import TradeProposal
    from ..trading.models.reconciliation import ReconciliationRun

    def _count_state(state: str) -> int:
        stmt = select(func.count()).select_from(TradeProposal).where(
            TradeProposal.state == state
        )
        if environment:
            stmt = stmt.where(TradeProposal.environment == environment)
        return int(session.exec(stmt).one())

    def _count_health(health: str) -> int:
        stmt = select(func.count()).select_from(ReconciliationRun).where(
            ReconciliationRun.health == health
        )
        if environment:
            stmt = stmt.where(ReconciliationRun.environment == environment)
        return int(session.exec(stmt).one())

    return GlobalRiskStatusOut(
        emergency_stop_active=bool(getattr(_settings, "emergency_stop_enabled", False)),
        submission_enabled=bool(getattr(_settings, "live_submission_enabled", False)),
        unknown_proposals=_count_state("UNKNOWN"),
        reconciling_proposals=_count_state("RECONCILING"),
        degraded_agents=_count_health("DEGRADED"),
        stale_agents=_count_health("STALE"),
    )


# --------------------------------------------------------------------------- #
# Launch readiness + platform risk (Plan 7 Phase 4) — admin, read-only
# --------------------------------------------------------------------------- #
class LaunchGateOut(BaseModel):
    name: str
    status: str
    reason: str


class LaunchReadinessOut(BaseModel):
    gates: list[LaunchGateOut]
    pass_count: int
    fail_count: int
    unknown_count: int
    overall_ready: bool
    blocking_gates: list[str]
    unresolved_gates: list[str]
    submission_disabled: bool


@admin_read_router.get("/launch-readiness", response_model=LaunchReadinessOut)
def launch_readiness(
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> LaunchReadinessOut:
    from ..config import settings as _settings
    from ..ops.launch_readiness import (
        blocking_gates,
        build_launch_gates,
        launch_overall_ready,
        launch_totals,
        unresolved_gates,
    )

    checks = build_launch_gates(_settings, session=session, observations={})
    totals = launch_totals(checks)
    return LaunchReadinessOut(
        gates=[LaunchGateOut(name=c.name, status=c.status, reason=c.reason) for c in checks],
        pass_count=totals.get("PASS", 0),
        fail_count=totals.get("FAIL", 0),
        unknown_count=totals.get("UNKNOWN", 0),
        overall_ready=launch_overall_ready(checks),
        blocking_gates=blocking_gates(checks),
        unresolved_gates=unresolved_gates(checks),
        submission_disabled=not bool(getattr(_settings, "live_submission_enabled", False)),
    )


class PlatformRiskOut(BaseModel):
    environment: Optional[str]
    modeled_gross_exposure: str
    venue_exposure: str
    account_exposure: str
    active_agents: int
    halted_agents: int
    unknown_orders: int
    unreconciled_orders: int
    stale_reconciliations: int
    stale_workers: int
    stale_market_data: str
    thresholds_configured: bool
    notes: list[str]


@admin_read_router.get("/platform-risk", response_model=PlatformRiskOut)
def platform_risk(
    environment: Optional[str] = Query(default=None, pattern="^(testnet|mainnet)$"),
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> PlatformRiskOut:
    from ..ops.platform_risk import build_platform_risk

    p = build_platform_risk(session, environment=environment)
    return PlatformRiskOut(
        environment=p.environment,
        modeled_gross_exposure=p.modeled_gross_exposure,
        venue_exposure=p.venue_exposure,
        account_exposure=p.account_exposure,
        active_agents=p.active_agents,
        halted_agents=p.halted_agents,
        unknown_orders=p.unknown_orders,
        unreconciled_orders=p.unreconciled_orders,
        stale_reconciliations=p.stale_reconciliations,
        stale_workers=p.stale_workers,
        stale_market_data=p.stale_market_data,
        thresholds_configured=p.thresholds_configured,
        notes=list(p.notes),
    )


# --------------------------------------------------------------------------- #
# Subsystem availability (honest, no fabricated data)
# --------------------------------------------------------------------------- #
class SubsystemStatus(BaseModel):
    subsystem: str
    available: bool
    detail: str


@admin_read_router.get("/subsystems", response_model=list[SubsystemStatus])
def subsystem_availability(
    admin: AdminPrincipal = Depends(require_admin_principal),
    session: Session = Depends(get_session),
) -> list[SubsystemStatus]:
    live_agents = _count(session, LiveAgent)
    return [
        SubsystemStatus(subsystem="live_agents", available=True,
                        detail=f"{live_agents} row(s)"),
        SubsystemStatus(subsystem="vault_summary", available=False, detail=_NOT_AVAILABLE),
        SubsystemStatus(subsystem="recent_orders", available=False, detail=_NOT_AVAILABLE),
        SubsystemStatus(subsystem="reconciliation", available=False, detail=_NOT_AVAILABLE),
        SubsystemStatus(subsystem="risk_halts", available=False, detail=_NOT_AVAILABLE),
        SubsystemStatus(subsystem="fee_summary", available=False, detail=_NOT_AVAILABLE),
    ]


__all__ = ["admin_read_router"]
