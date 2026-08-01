"""Wallet-signature authentication endpoints (hardened EIP-191)."""
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlmodel import Session

from ..database import get_session
from ..schemas import AuthMeOut, AuthNonceOut, AuthNonceRequest, AuthSessionOut, AuthVerifyRequest
from pydantic import BaseModel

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
from ..services.wallet_binding import list_wallets, remove_wallet, resolve_user_id_for_wallet

router = APIRouter(prefix="/auth", tags=["auth"])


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
