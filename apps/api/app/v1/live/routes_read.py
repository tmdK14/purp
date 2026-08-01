"""Read-only projection routes for ``/v1/live`` (Plan 5).

Every agent-scoped route authorizes through :func:`live_agent_context` (shared
authz + authoritative subaccount from the binding). Responses are projection
schemas; no ORM model, secret, or internal token is ever returned.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.database import get_session
from app.services.auth import Principal, require_wallet_principal
from app.trading.models.compliance import EligibilityDecision
from app.trading.models.execution import (
    BalanceSnapshot,
    PositionSnapshot,
    ReconciliationIncident,
    VenueFill,
    VenueOrder,
)
from app.trading.models.fees import FeeEvent
from app.trading.models.live_agent import LiveAgent
from app.trading.models.notifications import NotificationEvent
from app.trading.models.ownership import LiveAgentOwnershipBinding
from app.v1.live import schemas as S
from app.v1.live.dependencies import (
    LiveAgentContext,
    live_agent_context,
    require_user,
)
from app.v1.live.readiness import aggregate_readiness
from app.v1.money import qs

router = APIRouter(prefix="/v1/live", tags=["live"])


def _d(value) -> str:
    return qs(value if isinstance(value, Decimal) else Decimal(str(value or 0)))


# --------------------------------------------------------------------------- #
# Agents
# --------------------------------------------------------------------------- #
@router.get("/agents", response_model=list[S.LiveAgentSummaryOut])
def list_agents(
    principal: Principal = Depends(require_wallet_principal),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[S.LiveAgentSummaryOut]:
    bindings = session.exec(
        select(LiveAgentOwnershipBinding).where(
            LiveAgentOwnershipBinding.owner_user_id == user_id,
            LiveAgentOwnershipBinding.transfer_state == "ACTIVE",
        )
    ).all()
    ids = [b.live_agent_id for b in bindings]
    out: list[S.LiveAgentSummaryOut] = []
    for la in session.exec(select(LiveAgent).where(LiveAgent.id.in_(ids))).all() if ids else []:
        report = aggregate_readiness(
            lifecycle_state=la.state, requested_environment=la.environment,
            satisfied_gates=frozenset(), now=datetime.now(timezone.utc),
        )
        out.append(
            S.LiveAgentSummaryOut(
                id=la.id, environment=la.environment, lifecycle_state=la.state,
                display_state=report.display_state, created_at=la.created_at,
                updated_at=la.updated_at,
            )
        )
    return out


def _state_out(ctx: LiveAgentContext) -> S.LiveAgentStateOut:
    la = ctx.live_agent
    report = aggregate_readiness(
        lifecycle_state=la.state, requested_environment=la.environment,
        satisfied_gates=_satisfied_gates(ctx), now=datetime.now(timezone.utc),
    )
    return S.LiveAgentStateOut(
        lifecycle_state=report.lifecycle_state, readiness_state=report.readiness_state,
        display_state=report.display_state, environment=report.environment,
    )


@router.get("/agents/{agent_id}", response_model=S.LiveAgentDetailOut)
def agent_detail(ctx: LiveAgentContext = Depends(live_agent_context)) -> S.LiveAgentDetailOut:
    la = ctx.live_agent
    return S.LiveAgentDetailOut(
        id=la.id, environment=la.environment, state=_state_out(ctx),
        active_strategy_version_id=la.active_strategy_version_id,
        active_mandate_version_id=la.active_mandate_version_id,
        venue_account_index=ctx.auth.subaccount_index,
        created_at=la.created_at, updated_at=la.updated_at,
    )


def _satisfied_gates(ctx: LiveAgentContext) -> frozenset[str]:
    """Compute the authoritatively-satisfied gates. External / BLOCKED_REQUIRED
    gates are never included (no config/flag can satisfy them)."""
    s: set[str] = set()
    session = ctx.session
    # Eligibility (user-actionable)
    from app.trading.compliance.eligibility import EligibilityService, EligibilityState
    try:
        st = EligibilityService().current_state(
            session, user_id=ctx.user_id, environment=ctx.live_agent.environment,
            now=datetime.now(timezone.utc),
        )
        if st == EligibilityState.APPROVED:
            s.add("ELIGIBILITY_APPROVED")
    except Exception:
        pass
    # Email / push readiness
    from app.trading.notifications.email_verification import is_email_ready
    from app.trading.notifications.push_verification import is_push_ready
    now = datetime.now(timezone.utc)
    try:
        if is_email_ready(session, user_id=ctx.user_id, environment=ctx.live_agent.environment, now=now):
            s.add("EMAIL_VERIFIED")
    except Exception:
        pass
    try:
        if is_push_ready(session, user_id=ctx.user_id, environment=ctx.live_agent.environment, now=now):
            s.add("PUSH_VERIFIED")
    except Exception:
        pass
    if ctx.live_agent.active_strategy_version_id is not None:
        s.add("CURRENT_STRATEGY_VERSION")
    if ctx.live_agent.active_mandate_version_id is not None:
        s.add("CURRENT_MANDATE_VERSION")
    return frozenset(s)


@router.get("/agents/{agent_id}/readiness", response_model=S.LiveReadinessOut)
def agent_readiness(ctx: LiveAgentContext = Depends(live_agent_context)) -> S.LiveReadinessOut:
    la = ctx.live_agent
    report = aggregate_readiness(
        lifecycle_state=la.state, requested_environment=la.environment,
        satisfied_gates=_satisfied_gates(ctx), now=datetime.now(timezone.utc),
    )
    return S.LiveReadinessOut(
        lifecycle_state=report.lifecycle_state, readiness_state=report.readiness_state,
        display_state=report.display_state, environment=report.environment,
        snapshot_version=report.snapshot_version,
        blockers=[
            S.LiveBlockerOut(
                code=b.code, status=b.status, evidence_ref=b.evidence_ref,
                last_checked=b.last_checked, externally_verifiable=b.externally_verifiable,
                blocked_required=b.blocked_required, user_action_available=b.user_action_available,
            )
            for b in report.blockers
        ],
    )


# --------------------------------------------------------------------------- #
# Execution reads
# --------------------------------------------------------------------------- #
@router.get("/agents/{agent_id}/positions", response_model=list[S.LivePositionOut])
def positions(ctx: LiveAgentContext = Depends(live_agent_context)) -> list[S.LivePositionOut]:
    rows = ctx.session.exec(
        select(PositionSnapshot).where(PositionSnapshot.live_agent_id == ctx.live_agent.id)
    ).all()
    return [
        S.LivePositionOut(
            market=r.market, signed_size=_d(r.signed_size), avg_entry_price=_d(r.avg_entry_price),
            position_value=_d(r.position_value), unrealized_pnl=_d(r.unrealized_pnl),
            liquidation_price=(_d(r.liquidation_price) if r.liquidation_price is not None else None),
            observed_at=r.observed_at,
        )
        for r in rows
    ]


@router.get("/agents/{agent_id}/balances", response_model=Optional[S.LiveBalanceOut])
def balances(ctx: LiveAgentContext = Depends(live_agent_context)) -> Optional[S.LiveBalanceOut]:
    r = ctx.session.exec(
        select(BalanceSnapshot)
        .where(BalanceSnapshot.live_agent_id == ctx.live_agent.id)
        .order_by(BalanceSnapshot.observed_at.desc())
    ).first()
    if r is None:
        return None
    return S.LiveBalanceOut(
        collateral=_d(r.collateral), available_balance=_d(r.available_balance),
        total_asset_value=_d(r.total_asset_value), observed_at=r.observed_at,
        reconciliation_fresh=True,
    )


@router.get("/agents/{agent_id}/orders", response_model=list[S.LiveOrderOut])
def orders(ctx: LiveAgentContext = Depends(live_agent_context)) -> list[S.LiveOrderOut]:
    rows = ctx.session.exec(
        select(VenueOrder).where(VenueOrder.live_agent_id == ctx.live_agent.id)
    ).all()
    return [
        S.LiveOrderOut(
            client_order_index=r.client_order_index, market=getattr(r, "market", ""),
            side=getattr(r, "side", ""), order_type=getattr(r, "order_type", ""),
            reduce_only=bool(getattr(r, "reduce_only", False)), state=r.state,
            quantity=_d(getattr(r, "quantity", 0)),
            limit_price=(_d(r.limit_price) if getattr(r, "limit_price", None) is not None else None),
            cumulative_filled_qty=_d(getattr(r, "cumulative_filled_qty", 0)),
            average_fill_price=(_d(r.average_fill_price) if getattr(r, "average_fill_price", None) is not None else None),
            submitted_at=getattr(r, "submitted_at", None),
            acknowledged_at=getattr(r, "acknowledged_at", None),
            resolved_at=getattr(r, "resolved_at", None),
        )
        for r in rows
    ]


@router.get("/agents/{agent_id}/fills", response_model=list[S.LiveFillOut])
def fills(ctx: LiveAgentContext = Depends(live_agent_context)) -> list[S.LiveFillOut]:
    rows = ctx.session.exec(
        select(VenueFill).where(VenueFill.live_agent_id == ctx.live_agent.id)
    ).all()
    return [
        S.LiveFillOut(
            client_order_index=getattr(r, "client_order_index", 0),
            market=getattr(r, "market", ""), size=_d(r.size), price=_d(r.price),
            fee=_d(r.fee), is_maker=bool(r.is_maker), filled_at=r.filled_at,
        )
        for r in rows
    ]


@router.get("/agents/{agent_id}/incidents", response_model=list[S.LiveIncidentOut])
def incidents(ctx: LiveAgentContext = Depends(live_agent_context)) -> list[S.LiveIncidentOut]:
    rows = ctx.session.exec(
        select(ReconciliationIncident).where(
            ReconciliationIncident.live_agent_id == ctx.live_agent.id
        )
    ).all()
    return [
        S.LiveIncidentOut(
            id=r.id, kind="reconciliation", reason=getattr(r, "reason", ""),
            severity=getattr(r, "severity", ""), resolved=bool(getattr(r, "resolved", False)),
            detected_at=getattr(r, "detected_at", datetime.now(timezone.utc)),
            resolved_at=getattr(r, "resolved_at", None),
        )
        for r in rows
    ]


@router.get("/agents/{agent_id}/fee-obligations", response_model=list[S.LiveFeeObligationOut])
def fee_obligations(ctx: LiveAgentContext = Depends(live_agent_context)) -> list[S.LiveFeeObligationOut]:
    rows = ctx.session.exec(
        select(FeeEvent).where(FeeEvent.live_agent_id == ctx.live_agent.id)
    ).all()
    return [
        S.LiveFeeObligationOut(
            fee_event_id=r.id, realization_event_id=r.realization_event_id,
            performance_fee=_d(r.performance_fee), obligation_state=r.obligation_state,
            accounting_ruleset_version=r.accounting_ruleset_version, created_at=r.created_at,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# User-scoped reads (eligibility, notifications)
# --------------------------------------------------------------------------- #
@router.get("/eligibility", response_model=S.LiveEligibilityOut)
def eligibility(
    principal: Principal = Depends(require_wallet_principal),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    environment: str = "mainnet",
) -> S.LiveEligibilityOut:
    from app.trading.compliance.eligibility import EligibilityService
    svc = EligibilityService()
    latest = svc.latest_decision(session, user_id=user_id, environment=environment)
    state = svc.current_state(
        session, user_id=user_id, environment=environment, now=datetime.now(timezone.utc)
    )
    return S.LiveEligibilityOut(
        state=state.value if hasattr(state, "value") else str(state),
        reason_class=(latest.reason_code if latest else None),
        policy_version=(latest.eligibility_policy_version if latest else None),
        expires_at=(latest.expires_at if latest else None),
        checked_at=(latest.created_at if latest else None),
    )


@router.get("/notification-readiness", response_model=S.LiveNotificationReadinessOut)
def notification_readiness(
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    environment: str = "mainnet",
) -> S.LiveNotificationReadinessOut:
    from app.trading.compliance.eligibility import EligibilityService, EligibilityState
    from app.trading.notifications.email_verification import is_email_ready
    from app.trading.notifications.push_verification import is_push_ready
    from app.trading.models.notifications import PushSubscription
    now = datetime.now(timezone.utc)
    email_ok = is_email_ready(session, user_id=user_id, environment=environment, now=now)
    push_ok = is_push_ready(session, user_id=user_id, environment=environment, now=now)
    tested = session.exec(
        select(PushSubscription).where(
            PushSubscription.user_id == user_id,
            PushSubscription.environment == environment,
            PushSubscription.status == "TESTED",
        )
    ).all()
    elig = EligibilityService().current_state(session, user_id=user_id, environment=environment, now=now)
    elig_ok = elig == EligibilityState.APPROVED
    return S.LiveNotificationReadinessOut(
        email=S.LiveEmailReadinessOut(verified=email_ok),
        push=S.LivePushReadinessOut(ready=push_ok, tested_device_count=len(tested)),
        eligibility_approved=elig_ok,
        mainnet_notification_ready=bool(email_ok and push_ok and elig_ok),
    )


@router.get("/notifications", response_model=S.LiveNotificationListOut)
def notifications(
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    environment: str = "mainnet",
) -> S.LiveNotificationListOut:
    rows = session.exec(
        select(NotificationEvent).where(
            NotificationEvent.user_id == user_id,
            NotificationEvent.environment == environment,
        )
    ).all()
    return S.LiveNotificationListOut(
        notifications=[
            S.LiveNotificationOut(
                id=r.id, incident_id=r.incident_id, event_type=r.event_type,
                material_state_version=r.material_state_version, channel=r.channel,
                final_status=r.final_status, unread=(r.final_status != "READ"),
                created_at=r.created_at,
            )
            for r in rows
        ]
    )
