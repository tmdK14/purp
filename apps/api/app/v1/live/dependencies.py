"""Shared FastAPI dependencies for the ``/v1/live`` surface (Plan 5).

Every agent-scoped route depends on :func:`live_agent_context`, which resolves
the authenticated wallet principal to a user id, loads the live agent, and
authorizes ownership + subaccount through the single :mod:`authz` service. Typed
:class:`LiveApiError`s are converted to stable HTTP envelopes.
"""
from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException
from sqlmodel import Session, select

from app.database import get_session
from app.services.auth import Principal, require_wallet_principal
from app.trading.models.live_agent import LiveAgent
from app.v1.live.authz import AgentAuthContext, authorize_agent
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.models import User


def to_http_exception(err: LiveApiError) -> HTTPException:
    """Convert a typed live error into a stable HTTP envelope the UI switches on."""
    return HTTPException(status_code=err.status_code, detail=err.to_envelope()["error"])


def resolve_user_id(session: Session, address: str) -> int | None:
    """Map an authenticated wallet to its authoritative user via the wallet-binding
    model, so any of a user's verified wallets resolves the SAME user (and thus
    the same agent ownership). Falls back to the legacy User row for safety."""
    from app.services.wallet_binding import resolve_user_id_for_wallet

    uid = resolve_user_id_for_wallet(session, address)
    if uid is not None:
        return uid
    user = session.exec(
        select(User).where(User.wallet_address == address.lower())
    ).first()
    return user.id if user is not None else None


@dataclass
class LiveAgentContext:
    principal: Principal
    user_id: int
    live_agent: LiveAgent
    auth: AgentAuthContext
    session: Session


def live_agent_context(
    agent_id: int,
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
) -> LiveAgentContext:
    """Authorize an agent-scoped request. Raises stable typed HTTP errors."""
    user_id = resolve_user_id(session, principal.address)
    if user_id is None:
        raise to_http_exception(LiveApiError(LiveErrorCode.AUTHENTICATION_REQUIRED))
    live_agent = session.get(LiveAgent, agent_id)
    if live_agent is None:
        raise to_http_exception(LiveApiError(LiveErrorCode.AGENT_NOT_FOUND))
    try:
        auth = authorize_agent(
            session,
            live_agent_id=agent_id,
            principal_user_id=user_id,
            environment=live_agent.environment,
        )
    except LiveApiError as err:
        raise to_http_exception(err)
    return LiveAgentContext(
        principal=principal, user_id=user_id, live_agent=live_agent,
        auth=auth, session=session,
    )


def require_user(
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
) -> int:
    """Resolve the authenticated user id for non-agent-scoped routes."""
    user_id = resolve_user_id(session, principal.address)
    if user_id is None:
        raise to_http_exception(LiveApiError(LiveErrorCode.AUTHENTICATION_REQUIRED))
    return user_id


def idempotency_key_header(
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> str:
    """Require a well-formed Idempotency-Key on state-changing routes."""
    if not idempotency_key or not (8 <= len(idempotency_key) <= 128):
        raise to_http_exception(
            LiveApiError(
                LiveErrorCode.VALIDATION_ERROR,
                "a valid Idempotency-Key header (8-128 chars) is required",
            )
        )
    return idempotency_key
