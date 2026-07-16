"""Wallet-signature authentication endpoints."""
from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..database import get_session
from ..schemas import AuthMeOut, AuthNonceOut, AuthNonceRequest, AuthSessionOut, AuthVerifyRequest
from ..services.auth import Principal, issue_nonce, require_principal, verify_signature

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/nonce", response_model=AuthNonceOut)
def nonce(req: AuthNonceRequest, session: Session = Depends(get_session)):
    raw, record = issue_nonce(session, req.address)
    return AuthNonceOut(nonce=raw, message=record.message, expires_at=record.expires_at)


@router.post("/verify", response_model=AuthSessionOut)
def verify(req: AuthVerifyRequest, session: Session = Depends(get_session)):
    raw, record = verify_signature(session, req.address, req.nonce, req.signature)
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
