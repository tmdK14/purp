"""Wallet-signature authentication endpoints (hardened EIP-191)."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..database import get_session
from ..schemas import (
    AuthMeOut,
    AuthNonceOut,
    AuthNonceRequest,
    AuthSessionOut,
    AuthVerifyRequest,
    PrivyExchangeRequest,
)
from pydantic import BaseModel, ValidationError

from ..services.auth import (
    Principal,
    audit,
    issue_nonce,
    require_principal,
    require_wallet_principal,
    revoke_all_sessions,
    revoke_session,
    verify_add_wallet,
    verify_signature,
)
from ..services.privy_exchange import PrivyExchangeError, exchange_privy_session
from ..services.wallet_binding import list_wallets, remove_wallet, resolve_user_id_for_wallet

router = APIRouter(prefix="/auth", tags=["auth"])


def _auth_failed_response() -> JSONResponse:
    """Fixed, generic 401 for missing/empty/malformed token headers."""
    return JSONResponse(
        status_code=401, content={"error": "AUTHENTICATION_FAILED", "message": "Authentication failed"}
    )


def _invalid_request_response() -> JSONResponse:
    """Fixed, generic 400 for malformed JSON / body / field types (never 422; no
    Pydantic detail is exposed)."""
    return JSONResponse(
        status_code=400, content={"error": "INVALID_REQUEST", "message": "Invalid request"}
    )


def _run_privy_exchange(
    session: Session,
    *,
    address: str,
    nonce: str,
    signature: str,
    access_token: str,
    identity_token: str,
    origin: str | None,
) -> AuthSessionOut:
    """Runs ENTIRELY in a worker thread (via ``run_in_threadpool``): the blocking
    exchange -- DB round-trips, EIP-191 recovery, atomic nonce consume, and commit
    -- AND all ORM attribute access. Returns a plain ``AuthSessionOut`` so no live
    ORM object crosses back to the event-loop thread. ``PrivyExchangeError``
    propagates out to the async route for translation, so every public contract
    (400/401/409/503) stays identical."""
    raw_token, record = exchange_privy_session(
        session,
        address=address,
        nonce=nonce,
        signature=signature,
        access_token=access_token,
        identity_token=identity_token,
        origin=origin,
    )
    return AuthSessionOut(
        token=raw_token,
        address=record.address,
        scopes=record.scopes.split(","),
        expires_at=record.expires_at,
    )


class AddWalletNonceRequest(BaseModel):
    address: str


class AddWalletVerifyRequest(BaseModel):
    address: str
    nonce: str
    signature: str


class RemoveWalletRequest(BaseModel):
    address: str


class WalletBindingOut(BaseModel):
    wallet_address: str
    is_primary: bool
    verified_at: object


class WalletListOut(BaseModel):
    wallets: list[WalletBindingOut]


def _current_user_id(principal: Principal, session: Session) -> int:
    uid = resolve_user_id_for_wallet(session, principal.address)
    if uid is None:
        raise HTTPException(status_code=401, detail="no user identity for session")
    return uid


@router.post("/nonce", response_model=AuthNonceOut)
def nonce(
    req: AuthNonceRequest,
    session: Session = Depends(get_session),
    origin: str | None = Header(default=None),
):
    raw, record = issue_nonce(session, req.address, origin=origin, action=req.action)
    return AuthNonceOut(nonce=raw, message=record.message, expires_at=record.expires_at)


@router.post("/verify", response_model=AuthSessionOut)
def verify(
    req: AuthVerifyRequest,
    session: Session = Depends(get_session),
    origin: str | None = Header(default=None),
):
    raw, record = verify_signature(
        session, req.address, req.nonce, req.signature, origin=origin, action=req.action
    )
    return AuthSessionOut(
        token=raw, address=record.address, scopes=record.scopes.split(","), expires_at=record.expires_at,
    )


@router.post(
    "/privy/exchange",
    response_model=AuthSessionOut,
    responses={
        400: {"description": "INVALID_REQUEST"},
        401: {"description": "AUTHENTICATION_FAILED"},
        404: {"description": "Not Found (Privy auth disabled)"},
        409: {"description": "PRIMARY_WALLET_MISMATCH"},
        429: {"description": "rate limited (mutation limiter)"},
        503: {"description": "AUTH_SERVICE_UNAVAILABLE"},
    },
    # No body param (manual parsing below) AND tokens read from headers rather than
    # declared as FastAPI params -> the framework never auto-adds a 422, so the
    # documented contract stays 400-only. Request schema + both required headers are
    # documented explicitly via openapi_extra.
    openapi_extra={
        "parameters": [
            {"name": "authorization", "in": "header", "required": True,
             "schema": {"type": "string"}, "description": "Bearer <Privy access token>"},
            {"name": "privy-id-token", "in": "header", "required": True,
             "schema": {"type": "string"}, "description": "Privy identity token"},
        ],
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": PrivyExchangeRequest.model_json_schema()}},
        },
    },
)
async def privy_exchange(request: Request, session: Session = Depends(get_session)):
    # Feature flag FIRST: disabled behaves like a non-existent route (generic 404),
    # without parsing credentials, calling the exchange service, or touching the DB.
    if not settings.privy_auth_enabled:
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    authorization = request.headers.get("authorization")
    privy_id_token = request.headers.get("privy-id-token")
    # Required token headers -> fixed generic 401 (never reveal which/why).
    if not authorization or not authorization.lower().startswith("bearer "):
        return _auth_failed_response()
    access_token = authorization[len("bearer "):].strip()
    if not access_token or not privy_id_token or not privy_id_token.strip():
        return _auth_failed_response()

    origin = request.headers.get("origin")

    # Manual body validation so malformed JSON / fields / types -> 400 (never 422).
    try:
        body = await request.json()
    except Exception:
        return _invalid_request_response()
    if not isinstance(body, dict):
        return _invalid_request_response()
    try:
        req = PrivyExchangeRequest.model_validate(body)
    except ValidationError:
        return _invalid_request_response()  # do NOT expose Pydantic details

    # Offload the fully-synchronous, potentially blocking exchange (and all ORM
    # access) to a worker thread so the event loop stays responsive under
    # nonce/lock contention. Only a plain AuthSessionOut crosses back to the loop.
    try:
        return await run_in_threadpool(
            _run_privy_exchange,
            session,
            address=req.address,
            nonce=req.nonce,
            signature=req.signature,
            access_token=access_token,
            identity_token=privy_id_token,
            origin=origin,
        )
    except PrivyExchangeError as exc:
        # Every authentication failure returns the byte-identical canonical 401,
        # independent of the (internal) cause. 400 / 409 / 503 keep their fixed
        # code + public message. Never the internal reason or any token / DID / sid
        # / signature / binding / raw JWT-DB error.
        if exc.status_code == 401:
            return _auth_failed_response()
        return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "message": exc.message})


@router.get("/me", response_model=AuthMeOut)
def me(principal: Principal = Depends(require_principal), session: Session = Depends(get_session)):
    if principal.is_admin:
        return AuthMeOut(address="admin", scopes=["*"], expires_at=__import__("datetime").datetime.max)
    from ..models import UserSession

    record = session.get(UserSession, principal.session_id)
    return AuthMeOut(address=principal.address, scopes=sorted(principal.scopes), expires_at=record.expires_at)


@router.post("/logout", status_code=204)
def logout(principal: Principal = Depends(require_wallet_principal), session: Session = Depends(get_session)):
    revoke_session(session, principal.session_id)
    audit(session, principal, "auth.logout", "session", str(principal.session_id))
    session.commit()
    return Response(status_code=204)


@router.post("/logout-all", status_code=204)
def logout_all(principal: Principal = Depends(require_wallet_principal), session: Session = Depends(get_session)):
    count = revoke_all_sessions(session, principal.address)
    audit(session, principal, "auth.logout_all", "session", str(principal.session_id), revoked_count=count)
    session.commit()
    return Response(status_code=204)


# --------------------------------------------------------------------------- #
# Multi-wallet identity: explicit add-wallet / list / remove (Plan 5)
# --------------------------------------------------------------------------- #
@router.post("/wallets/nonce", response_model=AuthNonceOut)
def add_wallet_nonce(
    req: AddWalletNonceRequest,
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
    origin: str | None = Header(default=None),
):
    """Issue an add-wallet challenge for a NEW wallet, bound to the current
    session (action='add-wallet'). Requires an authenticated session."""
    _current_user_id(principal, session)
    raw, record = issue_nonce(
        session, req.address, origin=origin, action="add-wallet",
        session_ref=str(principal.session_id),
    )
    return AuthNonceOut(nonce=raw, message=record.message, expires_at=record.expires_at)


@router.post("/wallets/verify", response_model=WalletListOut)
def add_wallet_verify(
    req: AddWalletVerifyRequest,
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
    origin: str | None = Header(default=None),
):
    """Verify a fresh signature from the new wallet and attach it to the current
    user. A wallet already bound to another user is rejected."""
    uid = _current_user_id(principal, session)
    verify_add_wallet(session, current_user_id=uid, address=req.address,
                      nonce=req.nonce, signature=req.signature, origin=origin)
    return _wallet_list(session, uid)


@router.get("/wallets", response_model=WalletListOut)
def get_wallets(
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
):
    return _wallet_list(session, _current_user_id(principal, session))


@router.post("/wallets/remove", response_model=WalletListOut)
def delete_wallet(
    req: RemoveWalletRequest,
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
):
    from ..services.auth import _now

    uid = _current_user_id(principal, session)
    remove_wallet(session, user_id=uid, address=req.address, now=_now())
    return _wallet_list(session, uid)


def _wallet_list(session: Session, user_id: int) -> WalletListOut:
    return WalletListOut(wallets=[
        WalletBindingOut(wallet_address=b.wallet_address, is_primary=b.is_primary,
                         verified_at=b.verified_at)
        for b in list_wallets(session, user_id)
    ])
