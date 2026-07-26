"""EIP-191 wallet authentication with single-use nonces and opaque sessions."""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Header, HTTPException
from sqlmodel import Session, select

from ..config import settings
from ..database import get_session
from ..models import AuditEvent, AuthNonce, UserSession
from ..v1.observability.metrics import AUTH_FAILURES_TOTAL


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def normalize_address(address: str) -> str:
    value = address.strip().lower()
    if not value.startswith("0x") or len(value) != 42:
        raise HTTPException(status_code=400, detail="invalid EVM address")
    try:
        int(value[2:], 16)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid EVM address") from exc
    return value


def issue_nonce(session: Session, address: str) -> tuple[str, AuthNonce]:
    address = normalize_address(address)
    nonce = secrets.token_urlsafe(24)
    expires = _now() + timedelta(seconds=settings.auth_nonce_ttl_seconds)
    message = (
        f"Sign in to {settings.auth_domain}\n\n"
        f"Address: {address}\nNonce: {nonce}\n"
        f"Expires: {expires.isoformat()}\n"
        "This request will not trigger a blockchain transaction."
    )
    record = AuthNonce(address=address, nonce_hash=_hash(nonce), message=message, expires_at=expires)
    session.add(record)
    session.commit()
    session.refresh(record)
    return nonce, record


def verify_signature(session: Session, address: str, nonce: str, signature: str) -> tuple[str, UserSession]:
    address = normalize_address(address)
    record = session.exec(select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))).first()
    if record is None or record.address != address or record.used_at is not None:
        AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
        raise HTTPException(status_code=401, detail="invalid or used nonce")
    if _aware(record.expires_at) <= _now():
        AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
        raise HTTPException(status_code=401, detail="nonce expired")
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct

        recovered = Account.recover_message(encode_defunct(text=record.message), signature=signature).lower()
    except Exception as exc:  # noqa: BLE001
        AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
        raise HTTPException(status_code=401, detail="invalid signature") from exc
    if recovered != address:
        AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
        raise HTTPException(status_code=401, detail="signature does not match address")

    record.used_at = _now()
    raw_token = secrets.token_urlsafe(48)
    user_session = UserSession(
        address=address,
        token_hash=_hash(raw_token),
        expires_at=_now() + timedelta(hours=settings.auth_session_ttl_hours),
    )
    session.add(record)
    session.add(user_session)
    session.add(AuditEvent(actor_address=address, action="auth.login", resource_type="session"))
    session.commit()
    session.refresh(user_session)
    return raw_token, user_session


@dataclass(frozen=True)
class Principal:
    address: str
    scopes: frozenset[str]
    session_id: int | None = None
    # Permanently False: `require_principal` never mints an admin principal.
    # Admin authority is now exclusively the three explicit dependencies in
    # `app.v1.admin_auth` (`require_machine_admin`, `require_human_admin`,
    # `require_admin_principal`), which return a distinct `AdminPrincipal`
    # type so a caller can never be ambiguously "maybe admin".
    is_admin: bool = False


def require_principal(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        AUTH_FAILURES_TOTAL.labels(kind="session").inc()
        raise HTTPException(status_code=401, detail="wallet session required")
    raw = authorization.split(" ", 1)[1].strip()
    record = session.exec(select(UserSession).where(UserSession.token_hash == _hash(raw))).first()
    if record is None or record.revoked_at is not None or _aware(record.expires_at) <= _now():
        AUTH_FAILURES_TOTAL.labels(kind="session").inc()
        raise HTTPException(status_code=401, detail="invalid or expired session")
    record.last_seen_at = _now()
    session.add(record)
    session.commit()
    return Principal(
        address=record.address,
        scopes=frozenset(s for s in record.scopes.split(",") if s),
        session_id=record.id,
    )


def require_wallet_principal(
    principal: Principal = Depends(require_principal),
) -> Principal:
    """Require an authenticated wallet session, excluding admin-token principals."""
    if principal.is_admin:
        AUTH_FAILURES_TOTAL.labels(kind="session").inc()
        raise HTTPException(status_code=401, detail="wallet session required")
    return principal


def revoke_session(session: Session, session_id: str) -> None:
    """Revoke a single session by id. Idempotent: no-op if missing or already revoked."""
    rec = session.get(UserSession, session_id)
    if rec is not None and rec.revoked_at is None:
        rec.revoked_at = _now()
        session.add(rec)
        session.commit()


def revoke_all_sessions(session: Session, address: str) -> int:
    """Revoke every non-revoked session for the given address. Returns the count revoked."""
    rows = session.exec(select(UserSession).where(
        UserSession.address == address, UserSession.revoked_at.is_(None))).all()
    for rec in rows:
        rec.revoked_at = _now()
        session.add(rec)
    session.commit()
    return len(rows)


def require_scope(principal: Principal, scope: str) -> None:
    if "*" not in principal.scopes and scope not in principal.scopes:
        AUTH_FAILURES_TOTAL.labels(kind="session").inc()
        raise HTTPException(status_code=403, detail=f"missing scope: {scope}")


def audit(session: Session, principal: Principal, action: str, resource_type: str, resource_id: str, **metadata) -> None:
    import json

    session.add(AuditEvent(
        actor_address=principal.address, action=action, resource_type=resource_type,
        resource_id=resource_id, metadata_json=json.dumps(metadata, separators=(",", ":"), default=str),
    ))
