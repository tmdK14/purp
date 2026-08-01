"""Eligibility / email / push communication routes for ``/v1/live`` (Plan 5).

User-scoped (not agent-scoped). Eligibility refresh calls the fail-closed
production provider (returns PROVIDER_UNAVAILABLE until a real provider is
approved). The UI never receives detailed screening data.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.database import get_session
from app.trading.compliance.eligibility import EligibilityService
from app.trading.compliance.providers.ports import PRODUCTION_ELIGIBILITY_PROVIDER
from app.trading.models.notifications import PushSubscription
from app.trading.notifications.email_verification import is_email_ready
from app.trading.notifications.push_verification import (
    record_successful_test,
    register_subscription,
    revoke as revoke_push,
)
from app.v1.live import schemas as S
from app.v1.live.dependencies import idempotency_key_header, require_user, to_http_exception
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent

router = APIRouter(prefix="/v1/live", tags=["live-comms"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


@router.post("/eligibility/refresh", response_model=S.LiveEligibilityOut)
def refresh_eligibility(
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
    environment: str = "mainnet",
):
    try:
        def execute() -> CommandResult:
            result = PRODUCTION_ELIGIBILITY_PROVIDER.check_eligibility(
                user_id=user_id, environment=environment
            )
            state = result.state.value if hasattr(result.state, "value") else str(result.state)
            EligibilityService().record_decision(
                session, environment=environment, user_id=user_id, state=state,
                provider=result.provider, provider_event_id=result.provider_event_id,
                eligibility_policy_version=1,
            )
            session.commit()
            return CommandResult(status=200, body={"state": state},
                                 domain_key=f"elig:{result.provider}:{result.provider_event_id}",
                                 operation_reference=f"eligibility_refresh:{user_id}")
        run_idempotent(session, user_id=user_id, operation="refresh_eligibility",
                       key=key, payload={"environment": environment}, execute=execute,
                       environment=environment)
    except LiveApiError as e:
        raise to_http_exception(e)
    svc = EligibilityService()
    latest = svc.latest_decision(session, user_id=user_id, environment=environment)
    st = svc.current_state(session, user_id=user_id, environment=environment, now=_now())
    return S.LiveEligibilityOut(
        state=st.value if hasattr(st, "value") else str(st),
        reason_class=(latest.reason_code if latest else None),
        policy_version=(latest.eligibility_policy_version if latest else None),
        expires_at=(latest.expires_at if latest else None),
        checked_at=(latest.created_at if latest else None),
    )


@router.post("/push-subscriptions", response_model=S.LiveCommandAcceptedOut, status_code=201)
def register_push(
    body: S.LivePushRegisterIn,
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
    environment: str = "mainnet",
):
    try:
        def execute() -> CommandResult:
            sub = register_subscription(session, user_id=user_id, environment=environment,
                                        provider=body.provider, endpoint_ref=body.endpoint_ref, now=_now())
            session.commit()
            return CommandResult(status=201, body={"ok": True, "operation_reference": f"push:{sub.id}"},
                                 domain_key=f"push:{body.provider}:{body.endpoint_ref}",
                                 operation_reference=f"push:{sub.id}")
        _, data = run_idempotent(session, user_id=user_id, operation="register_push", key=key,
                                 payload=body.model_dump(), execute=execute, environment=environment)
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


@router.post("/push-subscriptions/test", response_model=S.LiveCommandAcceptedOut)
def test_push(
    body: S.LivePushTestIn,
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
    environment: str = "mainnet",
):
    try:
        def execute() -> CommandResult:
            try:
                record_successful_test(session, environment=environment, provider=body.provider,
                                       endpoint_ref=body.endpoint_ref, now=_now(), user_id=user_id)
            except (LookupError, ValueError) as exc:
                raise LiveApiError(LiveErrorCode.VALIDATION_ERROR, str(exc))
            session.commit()
            ref = f"push_test:{body.provider}:{body.endpoint_ref}"
            return CommandResult(status=200, body={"ok": True, "operation_reference": ref},
                                 domain_key=ref, operation_reference=ref)
        _, data = run_idempotent(session, user_id=user_id, operation="test_push", key=key,
                                 payload=body.model_dump(), execute=execute, environment=environment)
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


@router.post("/push-subscriptions/revoke", response_model=S.LiveCommandAcceptedOut)
def revoke_push_subscription(
    body: S.LivePushTestIn,
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    key: str = Depends(idempotency_key_header),
    environment: str = "mainnet",
):
    try:
        def execute() -> CommandResult:
            try:
                revoke_push(session, environment=environment, provider=body.provider,
                            endpoint_ref=body.endpoint_ref, now=_now(), user_id=user_id)
            except LookupError:
                # Idempotent no-op: nothing to revoke in THIS user's scope (a
                # device that does not exist for the caller is never touched).
                pass
            session.commit()
            ref = f"push_revoke:{body.provider}:{body.endpoint_ref}"
            return CommandResult(status=200, body={"ok": True, "operation_reference": ref},
                                 domain_key=ref, operation_reference=ref)
        _, data = run_idempotent(session, user_id=user_id, operation="revoke_push", key=key,
                                 payload=body.model_dump(), execute=execute, environment=environment)
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


@router.get("/push-subscriptions", response_model=S.LivePushReadinessOut)
def push_readiness(
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    environment: str = "mainnet",
):
    tested = session.exec(
        select(PushSubscription).where(
            PushSubscription.user_id == user_id,
            PushSubscription.environment == environment,
            PushSubscription.status == "TESTED",
        )
    ).all()
    return S.LivePushReadinessOut(ready=len(tested) > 0, tested_device_count=len(tested))


@router.get("/email-readiness", response_model=S.LiveEmailReadinessOut)
def email_readiness(
    user_id: int = Depends(require_user),
    session: Session = Depends(get_session),
    environment: str = "mainnet",
):
    ok = is_email_ready(session, user_id=user_id, environment=environment, now=_now())
    return S.LiveEmailReadinessOut(verified=ok)
