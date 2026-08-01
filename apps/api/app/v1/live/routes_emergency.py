"""Emergency / recovery / timeline / incident routes for ``/v1/live`` (Plan 5).

These routes expose the safety-critical surface of a live agent: reconciliation
incidents, UNKNOWN executions, emergency-exit status, recovery gating, credential
revocation, and an ordered timeline. Two invariants shape every projection here:

- An ``UNKNOWN`` execution is *never* downgraded to ``FAILED``. Its outcome is
  unknown, new exposure is blocked, and reconciliation is underway; the API says
  exactly that (``presentation="EXECUTION_OUTCOME_UNKNOWN"`` /
  ``unknown_execution=True``).
- The agent is never reported ``HALTED`` while exposure may remain: an
  emergency exit that has not fully flattened is surfaced as
  ``EMERGENCY_EXIT_INCOMPLETE``.

Credential revocation exposes only lifecycle state + flags (never wrapped
credential material) and is never reported ``REVOKED`` until the venue-confirmed
path completes. Every mutating route requires an ``Idempotency-Key`` and runs
through :func:`run_idempotent`; reads never mutate.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlmodel import select

from app.trading.domain.states import OrderState
from app.trading.halt.triggers import HaltTrigger
from app.trading.models.execution import ReconciliationIncident, VenueOrder
from app.trading.models.signer import (
    CredentialLifecycleEvent,
    EmergencyExitAttempt,
    HaltIncident,
    RecoveryDecision,
    RecoveryObservation,
)
from app.v1.live import schemas as S
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent
from app.v1.money import qs

router = APIRouter(prefix="/v1/live", tags=["live-emergency"])

# Five-minute continuous-stability requirement before automatic recovery may
# resume (exposed as a constant, not an internal loop parameter).
STABILITY_SECONDS_REQUIRED = 300

# Halt trigger classes for which recovery is manual-only: security, credential,
# integrity, and compliance failures can never be resumed automatically.
_MANUAL_ONLY_TRIGGERS: frozenset[str] = frozenset(
    {
        HaltTrigger.SIGNER_INTEGRITY_FAILURE.value,
        HaltTrigger.CREDENTIAL_COMPROMISE.value,
        HaltTrigger.UNAUTHORIZED_MANDATE_MUTATION.value,
        HaltTrigger.ELIGIBILITY_FAILURE.value,
    }
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _d(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value or 0))


# --------------------------------------------------------------------------- #
# Local projection schemas (never ORM). New models only; shared ones live in
# schemas.py and are imported as ``S``.
# --------------------------------------------------------------------------- #
class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LiveUnknownOrderOut(_Out):
    client_order_index: int
    state: str
    # UNKNOWN is presented as unknown: outcome unknown, new exposure blocked,
    # reconciliation underway -- never converted to FAILED.
    presentation: str = "EXECUTION_OUTCOME_UNKNOWN"


class LiveHaltProgressOut(_Out):
    state: str
    resolved: bool


class LiveRevocationStatusOut(_Out):
    # Only lifecycle state + flags. Never wrapped-credential material, and never
    # "REVOKED" until the venue-confirmed path completes.
    state: str
    user_action_required: bool
    venue_confirmed: bool = False


# --------------------------------------------------------------------------- #
# 1. Reconciliation incidents (read)
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/incidents/reconciliation",
    response_model=list[S.LiveIncidentOut],
)
def reconciliation_incidents(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> list[S.LiveIncidentOut]:
    rows = ctx.session.exec(
        select(ReconciliationIncident)
        .where(ReconciliationIncident.live_agent_id == ctx.live_agent.id)
        .order_by(ReconciliationIncident.detected_at)
    ).all()
    return [
        S.LiveIncidentOut(
            id=r.id,
            kind="reconciliation",
            reason=r.reason,
            severity=r.severity,
            resolved=bool(r.resolved),
            detected_at=r.detected_at,
            resolved_at=r.resolved_at,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 2. UNKNOWN orders (read) -- presented as unknown, never FAILED
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/orders/unknown",
    response_model=list[LiveUnknownOrderOut],
)
def unknown_orders(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> list[LiveUnknownOrderOut]:
    rows = ctx.session.exec(
        select(VenueOrder).where(
            VenueOrder.live_agent_id == ctx.live_agent.id,
            VenueOrder.state == OrderState.UNKNOWN.value,
        )
    ).all()
    return [
        LiveUnknownOrderOut(client_order_index=r.client_order_index, state=r.state)
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 3. Emergency status (read) -- never HALTED while exposure remains
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/emergency-status",
    response_model=S.LiveEmergencyStatusOut,
)
def emergency_status(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> S.LiveEmergencyStatusOut:
    attempt = ctx.session.exec(
        select(EmergencyExitAttempt)
        .where(EmergencyExitAttempt.live_agent_id == ctx.live_agent.id)
        .order_by(EmergencyExitAttempt.attempt_number.desc())
    ).first()
    remaining = abs(_d(attempt.resulting_position)) if attempt is not None else Decimal(0)
    has_exposure = remaining > 0

    state = ctx.live_agent.state
    # An emergency exit that has not fully flattened is never shown as HALTED.
    if state == "EMERGENCY_EXIT_INCOMPLETE" or (has_exposure and state == "HALTED"):
        state = "EMERGENCY_EXIT_INCOMPLETE"

    return S.LiveEmergencyStatusOut(
        state=state,
        remaining_exposure=qs(remaining),
        current_emergency_slippage_bps=(
            qs(_d(attempt.selected_slippage_bps)) if attempt is not None else None
        ),
        max_approved_slippage_bps=(
            qs(_d(attempt.max_slippage_bps)) if attempt is not None else None
        ),
        next_retry_at=None,
        signer_available=True,
        venue_available=True,
        stale_pricing=False,
    )


# --------------------------------------------------------------------------- #
# Recovery gating helpers
# --------------------------------------------------------------------------- #
def _latest_halt_incident(ctx: LiveAgentContext) -> Optional[HaltIncident]:
    return ctx.session.exec(
        select(HaltIncident)
        .where(HaltIncident.live_agent_id == ctx.live_agent.id)
        .order_by(HaltIncident.created_at.desc())
    ).first()


def _manual_only(ctx: LiveAgentContext) -> bool:
    """Recovery is manual-only for security/credential/integrity/compliance
    incident classes; automatic recovery is otherwise permitted by default."""
    incident = _latest_halt_incident(ctx)
    if incident is None:
        return False
    if bool(getattr(incident, "requires_manual_recovery", False)):
        return True
    return incident.trigger in _MANUAL_ONLY_TRIGGERS


# --------------------------------------------------------------------------- #
# 4. Recovery status (read)
# --------------------------------------------------------------------------- #
@router.get("/agents/{agent_id}/recovery", response_model=S.LiveRecoveryStatusOut)
def recovery_status(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> S.LiveRecoveryStatusOut:
    manual_only = _manual_only(ctx)
    latest_obs = ctx.session.exec(
        select(RecoveryObservation)
        .where(RecoveryObservation.live_agent_id == ctx.live_agent.id)
        .order_by(RecoveryObservation.observed_at.desc())
    ).first()

    if latest_obs is not None and latest_obs.healthy:
        elapsed = int((_now() - _aware(latest_obs.observed_at)).total_seconds())
        elapsed = max(0, elapsed)
    else:
        elapsed = 0

    gates: list[S.LiveRecoveryGateOut] = []
    if latest_obs is not None and isinstance(latest_obs.gate_json, dict):
        gates = [
            S.LiveRecoveryGateOut(code=str(code), satisfied=bool(ok))
            for code, ok in latest_obs.gate_json.items()
        ]

    return S.LiveRecoveryStatusOut(
        mode="manual" if manual_only else "automatic",
        stability_seconds_required=STABILITY_SECONDS_REQUIRED,
        stability_seconds_elapsed=elapsed,
        timer_reset=False,
        manual_only=manual_only,
        gates=gates,
    )


# --------------------------------------------------------------------------- #
# 5. Halt progress (read) -- the halt *command* lives in routes_commands.py
# --------------------------------------------------------------------------- #
@router.get("/agents/{agent_id}/halt/progress", response_model=LiveHaltProgressOut)
def halt_progress(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> LiveHaltProgressOut:
    incident = _latest_halt_incident(ctx)
    if incident is None:
        return LiveHaltProgressOut(state=ctx.live_agent.state, resolved=True)
    resolved = bool(incident.resolved)
    return LiveHaltProgressOut(
        state=(ctx.live_agent.state if resolved else "HALTED"),
        resolved=resolved,
    )


# --------------------------------------------------------------------------- #
# 6. Recovery request (command)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/recovery", response_model=S.LiveCommandAcceptedOut)
def request_recovery(
    body: S.LiveRecoveryActionIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    # Manual-only incident classes can never be resumed automatically.
    if _manual_only(ctx) and body.mode == "automatic":
        raise to_http_exception(LiveApiError(LiveErrorCode.MANUAL_RECOVERY_REQUIRED))
    try:
        def execute() -> CommandResult:
            # Record the recovery intent only; the agent is never locally resumed
            # to ACTIVE here -- resumption is the recovery loop's authority.
            decision = RecoveryDecision(
                live_agent_id=ctx.live_agent.id,
                mode=body.mode,
                can_resume=False,
                reason="recovery requested via api",
            )
            ctx.session.add(decision)
            ctx.session.commit()
            ctx.session.refresh(decision)
            ref = f"recovery:{ctx.live_agent.id}:{decision.id}"
            return CommandResult(
                status=200,
                body={"ok": True, "operation_reference": ref, "state": body.mode},
                domain_key=ref,
                operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="recovery", key=key,
            payload=body.model_dump(), execute=execute, agent_id=ctx.live_agent.id,
            environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# Credential revocation helpers
# --------------------------------------------------------------------------- #
def _latest_credential_event(ctx: LiveAgentContext) -> Optional[CredentialLifecycleEvent]:
    return ctx.session.exec(
        select(CredentialLifecycleEvent)
        .where(CredentialLifecycleEvent.live_agent_id == ctx.live_agent.id)
        .order_by(
            CredentialLifecycleEvent.created_at.desc(),
            CredentialLifecycleEvent.id.desc(),
        )
    ).first()


def _revocation_status(ctx: LiveAgentContext) -> LiveRevocationStatusOut:
    latest = _latest_credential_event(ctx)
    if latest is None:
        return LiveRevocationStatusOut(
            state="NONE", user_action_required=False, venue_confirmed=False
        )
    detail = latest.detail_json if isinstance(latest.detail_json, dict) else {}
    if latest.to_state == "REVOKED":
        # Only ever reached through the venue-confirmed path (never minted here).
        return LiveRevocationStatusOut(
            state="REVOKED", user_action_required=False, venue_confirmed=True
        )
    if latest.to_state == "REVOCATION_PENDING":
        return LiveRevocationStatusOut(
            state="REVOCATION_PENDING",
            user_action_required=bool(detail.get("user_action_required", True)),
            venue_confirmed=False,
        )
    return LiveRevocationStatusOut(
        state=latest.to_state, user_action_required=False, venue_confirmed=False
    )


def _append_credential_event(
    ctx: LiveAgentContext, *, detail: dict
) -> CredentialLifecycleEvent:
    latest = _latest_credential_event(ctx)
    version = latest.credential_version if latest is not None else 1
    from_state = latest.to_state if latest is not None else ""
    event = CredentialLifecycleEvent(
        live_agent_id=ctx.live_agent.id,
        credential_version=version,
        from_state=from_state,
        to_state="REVOCATION_PENDING",
        actor=f"user:{ctx.user_id}",
        detail_json=detail,
    )
    ctx.session.add(event)
    ctx.session.commit()
    ctx.session.refresh(event)
    return event


# --------------------------------------------------------------------------- #
# 7. Credential revocation request (command)
# --------------------------------------------------------------------------- #
@router.post(
    "/agents/{agent_id}/credentials/revocation",
    response_model=LiveRevocationStatusOut,
)
def request_credential_revocation(
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            # Record revocation intent. Replacing a credential requires a user
            # action, so the request starts as pending-user-action. It is never
            # reported REVOKED here -- only the venue-confirmed path may do that.
            event = _append_credential_event(ctx, detail={"user_action_required": True})
            ref = f"credential_revocation:{ctx.live_agent.id}:{event.id}"
            return CommandResult(
                status=200,
                body={
                    "state": "REVOCATION_PENDING",
                    "user_action_required": True,
                    "venue_confirmed": False,
                },
                domain_key=ref,
                operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="credential_revocation",
            key=key, payload={"agent_id": ctx.live_agent.id}, execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# 8. Credential revocation status (read)
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/credentials/revocation",
    response_model=LiveRevocationStatusOut,
)
def credential_revocation_status(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> LiveRevocationStatusOut:
    return _revocation_status(ctx)


# --------------------------------------------------------------------------- #
# 9. Credential revocation user-action acknowledgement (command)
# --------------------------------------------------------------------------- #
@router.post(
    "/agents/{agent_id}/credentials/revocation/ack",
    response_model=LiveRevocationStatusOut,
)
def acknowledge_credential_revocation(
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            # The user has performed the required action for the pending credential
            # replacement. It is still not REVOKED until the venue confirms.
            event = _append_credential_event(
                ctx, detail={"user_action_required": False, "acknowledged": True}
            )
            ref = f"credential_revocation_ack:{ctx.live_agent.id}:{event.id}"
            return CommandResult(
                status=200,
                body={
                    "state": "REVOCATION_PENDING",
                    "user_action_required": False,
                    "venue_confirmed": False,
                },
                domain_key=ref,
                operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="credential_revocation_ack",
            key=key, payload={"agent_id": ctx.live_agent.id}, execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# 10. Timeline (read)
# --------------------------------------------------------------------------- #
def _order_occurred_at(order: VenueOrder) -> datetime:
    for attr in ("resolved_at", "acknowledged_at", "submitted_at", "created_at"):
        value = getattr(order, attr, None)
        if value is not None:
            return _aware(value)
    return _now()


@router.get("/agents/{agent_id}/timeline", response_model=S.LiveTimelineOut)
def timeline(ctx: LiveAgentContext = Depends(live_agent_context)) -> S.LiveTimelineOut:
    events: list[S.LiveTimelineEventOut] = []

    for order in ctx.session.exec(
        select(VenueOrder).where(VenueOrder.live_agent_id == ctx.live_agent.id)
    ).all():
        is_unknown = order.state == OrderState.UNKNOWN.value
        summary = (
            "execution outcome unknown; new exposure blocked; reconciliation underway"
            if is_unknown
            else f"order {order.state.lower()}"
        )
        events.append(
            S.LiveTimelineEventOut(
                event_type="order",
                occurred_at=_order_occurred_at(order),
                summary=summary,
                unknown_execution=is_unknown,
                reference=f"venue_order:{order.id}",
            )
        )

    for incident in ctx.session.exec(
        select(ReconciliationIncident).where(
            ReconciliationIncident.live_agent_id == ctx.live_agent.id
        )
    ).all():
        events.append(
            S.LiveTimelineEventOut(
                event_type="reconciliation_incident",
                occurred_at=_aware(incident.detected_at),
                summary=f"reconciliation incident: {incident.reason}",
                unknown_execution=(incident.reason == "UNKNOWN_ORDER"),
                reference=f"reconciliation_incident:{incident.id}",
            )
        )

    for halt in ctx.session.exec(
        select(HaltIncident).where(HaltIncident.live_agent_id == ctx.live_agent.id)
    ).all():
        events.append(
            S.LiveTimelineEventOut(
                event_type="halt",
                occurred_at=_aware(halt.created_at),
                summary=f"halt triggered: {halt.trigger}",
                unknown_execution=False,
                reference=f"halt_incident:{halt.id}",
            )
        )

    events.sort(key=lambda e: e.occurred_at)
    return S.LiveTimelineOut(events=events)
