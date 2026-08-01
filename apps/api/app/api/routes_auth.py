"""Wallet-signature authentication endpoints (hardened EIP-191)."""
from fastapi import APIRouter, Depends, Header, Response
from sqlmodel import Session

from ..database import get_session
from ..schemas import AuthMeOut, AuthNonceOut, AuthNonceRequest, AuthSessionOut, AuthVerifyRequest
from ..services.auth import (
    Principal,
    audit,
    issue_nonce,
    require_principal,
    require_wallet_principal,
    revoke_all_sessions,
    revoke_session,
    verify_signature,
)

router = APIRouter(prefix="/auth", tags=["auth"])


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
