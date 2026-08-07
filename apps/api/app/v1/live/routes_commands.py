"""State-changing command routes for ``/v1/live`` (Plan 5).

Every command requires an ``Idempotency-Key`` and runs through
:func:`run_idempotent` from its first implementation (Decision P2), so the HTTP
record and each domain service's authoritative internal key are always both in
force. There are no generic PATCH/PUT lifecycle endpoints — only explicit
commands. Mainnet activation can never be enabled while a BLOCKED_REQUIRED gate
is unmet, and there is no admin/flag/dev override.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, Response
from sqlmodel import Session, select

from app.database import get_session
from app.models import StrategyAgent
from app.services.auth import Principal, require_wallet_principal
from app.trading.models.live_agent import LiveAgent
from app.trading.models.notifications import NotificationEvent
from app.v1.live import schemas as S
from app.v1.live.authz import bind_owner
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    require_user,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent
from app.v1.live.readiness import ReadinessState, aggregate_readiness

router = APIRouter(prefix="/v1/live", tags=["live-commands"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Create agent draft
# --------------------------------------------------------------------------- #
@router.post("/agents", response_model=S.LiveAgentDetailOut, status_code=201)
def create_draft(
    body: S.LiveAgentDraftIn,
    principal: Principal = Depends(require_wallet_principal),
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
) -> Response:
    try:
        def execute() -> CommandResult:
            sa = session.get(StrategyAgent, body.strategy_agent_id)
            if sa is None or sa.owner_user_id != user_id:
                raise LiveApiError(LiveErrorCode.AGENT_NOT_FOUND)
            la = LiveAgent(agent_id=sa.id, environment=body.environment, state="DRAFT")
            session.add(la)
            session.commit()
            session.refresh(la)
            bind_owner(session, live_agent_id=la.id, owner_user_id=user_id,
                       evidence="create_draft", now=_now())
            return CommandResult(
                status=201,
                body={"id": la.id, "environment": la.environment, "state": la.state},
                domain_key=f"live_agent:{la.id}", operation_reference=f"live_agent:{la.id}",
            )

        # environment is part of the request *content* (hashed), not the scope —
        # so the same key with a different environment is a typed conflict.
        status, data = run_idempotent(
            session, user_id=user_id, operation="create_draft", key=key,
            payload=body.model_dump(), execute=execute,
        )
    except LiveApiError as e:
        raise to_http_exception(e)
    la = session.get(LiveAgent, data["id"])
    detail = S.LiveAgentDetailOut(
        id=la.id, environment=la.environment,
        state=S.LiveAgentStateOut(lifecycle_state=la.state, readiness_state="BLOCKED",
                              display_state=la.state, environment=la.environment),
        active_strategy_version_id=la.active_strategy_version_id,
        active_mandate_version_id=la.active_mandate_version_id,
        venue_account_index=la.venue_account_index,
        created_at=la.created_at, updated_at=la.updated_at,
    )
    return Response(content=detail.model_dump_json(), status_code=status,
                    media_type="application/json")


# --------------------------------------------------------------------------- #
# Funding intent (fail-closed registry)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/funding/intents", status_code=201,
             response_model=S.LiveFundingIntentOut)
def create_funding_intent(
    body: S.LiveFundingIntentIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    from app.trading.funding.calldata import DepositAbi
    from app.trading.funding.deposit_intent import DepositIntentRequest, create_deposit_intent
    from app.trading.funding.registry import RegistryUnverified

    if ctx.auth.subaccount_index is None:
        raise to_http_exception(LiveApiError(LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                                             "agent subaccount not provisioned"))
    try:
        def execute() -> CommandResult:
            # The verified registry supplies the chain/token/ABI; if there is no
            # VERIFIED entry, create_deposit_intent fails closed. The ABI here is
            # a placeholder — the real one comes from verified evidence — and is
            # never reached in production because no VERIFIED entry exists.
            req = DepositIntentRequest(
                live_agent_id=ctx.live_agent.id, user_id=ctx.user_id,
                subaccount_index=ctx.auth.subaccount_index,
                environment=ctx.live_agent.environment, chain_id=0,
                token_address="0x0", user_wallet=body.user_wallet,
                amount_base_units=body.amount_base_units,
                recipient_account_index=ctx.auth.subaccount_index,
                intent_nonce=body.intent_nonce,
                deposit_abi=DepositAbi(method="deposit", selector="0x00000000",
                                       arg_types=("uint256", "uint256")),
                expires_at=_now() + timedelta(minutes=30),
            )
            intent, calls = create_deposit_intent(ctx.session, req, now=_now())
            # Return the FULL verified projection (with the backend-generated
            # approve+deposit calls) so the browser can render and verify the
            # exact transaction before the user's wallet signs it. The frontend
            # never builds calldata — it submits only what is returned here.
            projection = {
                "intent_id": intent.id, "environment": intent.environment,
                "chain_id": intent.chain_id, "token_address": intent.token_address,
                "token_decimals": intent.token_decimals,
                "amount_base_units": intent.amount_base_units, "amount": str(intent.amount),
                "spender": intent.spender, "destination_contract": intent.destination_contract,
                "recipient_account_index": intent.recipient_account_index,
                "registry_version": intent.registry_version,
                "expires_at": intent.expires_at.isoformat(), "state": intent.state,
                "calls": [
                    {"kind": c.kind, "to": c.to, "selector": c.selector, "calldata": c.calldata}
                    for c in calls
                ],
            }
            return CommandResult(status=201, body=projection,
                                 domain_key=intent.idempotency_key,
                                 operation_reference=f"deposit_intent:{intent.id}")

        status, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="create_funding_intent",
            key=key, payload=body.model_dump(), execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except RegistryUnverified:
        raise to_http_exception(LiveApiError(LiveErrorCode.CONTRACT_REGISTRY_UNVERIFIED))
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# Activation (mainnet blocked; no override)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/activation", response_model=S.LiveCommandAcceptedOut)
def request_activation(
    body: S.LiveActivationIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    from app.v1.live.routes_read import _satisfied_gates
    if body.environment != ctx.live_agent.environment:
        raise to_http_exception(LiveApiError(LiveErrorCode.ENVIRONMENT_MISMATCH))
    # Version references must be current.
    if body.strategy_version_id != ctx.live_agent.active_strategy_version_id:
        raise to_http_exception(LiveApiError(LiveErrorCode.VERSION_STALE))
    if body.mandate_version_id != ctx.live_agent.active_mandate_version_id:
        raise to_http_exception(LiveApiError(LiveErrorCode.VERSION_STALE))

    report = aggregate_readiness(
        lifecycle_state=ctx.live_agent.state, requested_environment=body.environment,
        satisfied_gates=_satisfied_gates(ctx), now=_now(),
    )
    # Activation binds to an immutable readiness snapshot: if the client submitted
    # a snapshot version, it must match the current one (else readiness changed).
    if body.readiness_snapshot_version is not None and (
        body.readiness_snapshot_version != report.snapshot_version
    ):
        raise to_http_exception(LiveApiError(LiveErrorCode.VERSION_STALE, "readiness snapshot changed"))
    if report.readiness_state is ReadinessState.BLOCKED:
        # No admin/flag/dev override exists. Mainnet stays blocked while any
        # BLOCKED_REQUIRED gate is unmet.
        code = (LiveErrorCode.MAINNET_BLOCKED if body.environment == "mainnet"
                else LiveErrorCode.READINESS_BLOCKED)
        raise to_http_exception(LiveApiError(code))
    try:
        def execute() -> CommandResult:
            return CommandResult(status=200, body={"ok": True, "operation_reference": f"activation:{ctx.live_agent.id}"},
                                 domain_key=f"activation:{ctx.live_agent.id}",
                                 operation_reference=f"activation:{ctx.live_agent.id}")
        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="activation", key=key,
            payload=body.model_dump(), execute=execute, agent_id=ctx.live_agent.id,
            environment=body.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# Halt (always available)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/halt", response_model=S.LiveCommandAcceptedOut)
def request_halt(
    body: S.LiveHaltIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    # Halt is available regardless of readiness/activation state (emergency path).
    try:
        def execute() -> CommandResult:
            from app.trading.models.signer import HaltIncident
            # Persist the user's kill-switch request as an authoritative, open
            # HaltIncident so the Plan 3 halt engine can consume it and
            # GET /halt/progress reflects it (not a fake success).
            incident = HaltIncident(
                live_agent_id=ctx.live_agent.id, trigger="USER_KILL_SWITCH",
                severity="critical", requires_manual_recovery=False,
                detail_json={"reason": body.reason, "requested_by": ctx.user_id},
                resolved=False, created_at=_now(),
            )
            ctx.session.add(incident)
            ctx.session.commit()
            ctx.session.refresh(incident)
            ref = f"halt_incident:{incident.id}"
            return CommandResult(status=200, body={"ok": True, "operation_reference": ref},
                                 domain_key=ref, operation_reference=ref)
        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="halt", key=key,
            payload=body.model_dump(), execute=execute, agent_id=ctx.live_agent.id,
            environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# Email verification request / confirm
# --------------------------------------------------------------------------- #
@router.post("/email-verification/request", response_model=S.LiveCommandAcceptedOut)
def email_verify_request(
    body: S.LiveEmailVerifyRequestIn,
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
    environment: str = "mainnet",
):
    from app.trading.notifications.email_verification import issue_verification
    import secrets
    try:
        def execute() -> CommandResult:
            token = secrets.token_urlsafe(24)
            rec = issue_verification(session, user_id=user_id, environment=environment,
                                     email=body.email, token=token,
                                     expires_at=_now() + timedelta(hours=1), now=_now())
            session.commit()
            # The raw token is delivered out-of-band by the provider, never stored
            # or returned in the API response.
            return CommandResult(status=200, body={"ok": True, "operation_reference": f"email_verification:{rec.id}"},
                                 domain_key=f"email_verification:{rec.id}",
                                 operation_reference=f"email_verification:{rec.id}")
        _, data = run_idempotent(session, user_id=user_id, operation="email_verify_request",
                                 key=key, payload=body.model_dump(), execute=execute,
                                 environment=environment)
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


@router.post("/email-verification/confirm", response_model=S.LiveCommandAcceptedOut)
def email_verify_confirm(
    body: S.LiveEmailVerifyConfirmIn,
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
    environment: str = "mainnet",
):
    from app.trading.notifications.email_verification import verify
    try:
        def execute() -> CommandResult:
            result = verify(session, user_id=user_id, environment=environment,
                            token=body.token, now=_now())
            session.commit()
            ok = getattr(result, "verified", None)
            ok = ok if ok is not None else bool(result)
            return CommandResult(status=200, body={"ok": bool(ok), "operation_reference": "email_verify"},
                                 domain_key="email_verify", operation_reference="email_verify")
        _, data = run_idempotent(session, user_id=user_id, operation="email_verify_confirm",
                                 key=key, payload=body.model_dump(), execute=execute,
                                 environment=environment)
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# Mark notification read (explicit command, not a generic PATCH)
# --------------------------------------------------------------------------- #
@router.post("/notifications/{notification_id}/read", response_model=S.LiveCommandAcceptedOut)
def mark_notification_read(
    notification_id: int,
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            row = session.get(NotificationEvent, notification_id)
            if row is None or row.user_id != user_id:
                raise LiveApiError(LiveErrorCode.AGENT_NOT_FOUND, "notification not found")
            row.final_status = "READ"
            row.updated_at = _now()
            session.add(row)
            session.commit()
            ref = f"notification:{notification_id}:read"
            return CommandResult(status=200, body={"ok": True, "operation_reference": ref},
                                 domain_key=ref, operation_reference=ref)
        _, data = run_idempotent(
            session, user_id=user_id, operation="mark_notification_read", key=key,
            payload={"notification_id": notification_id}, execute=execute,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)
