"""EIP-191 wallet authentication with single-use nonces and opaque sessions."""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Header, HTTPException
from sqlmodel import Session, select

from sqlalchemy import update

from ..config import settings
from ..database import get_session
from ..models import AuditEvent, AuthNonce, UserSession
from ..v1.observability.metrics import AUTH_FAILURES_TOTAL
from .auth_challenge import Challenge, ChallengeError, build_challenge, verify_challenge


def _canonical_origin() -> str:
    return f"https://{settings.auth_domain}"


def allowed_origins() -> frozenset[str]:
    """Origins the hardened challenge accepts (canonical + app subdomain + dev)."""
    d = settings.auth_domain
    return frozenset({
        f"https://{d}", f"https://app.{d}", f"https://www.{d}",
        "http://localhost:3000", "http://localhost:3001",
    })


def _content_hash(*, address, domain, origin, action, nonce_hash, issued_at, expires_at, session_ref) -> str:
    canonical = "|".join([
        address, domain, origin, action, nonce_hash,
        issued_at.isoformat(), expires_at.isoformat(), session_ref or "",
    ])
    return _hash(canonical)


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


def issue_nonce(
    session: Session,
    address: str,
    *,
    origin: str | None = None,
    action: str = "sign-in",
    session_ref: str | None = None,
) -> tuple[str, AuthNonce]:
    """Issue a hardened EIP-191 challenge binding domain/origin/wallet/nonce/
    issued-at/expiry/action. This is the ONLY challenge path (no weaker fallback)."""
    address = normalize_address(address)
    origin = origin or _canonical_origin()
    nonce = secrets.token_urlsafe(24)
    nonce_hash = _hash(nonce)
    issued = _now()
    expires = issued + timedelta(seconds=settings.auth_nonce_ttl_seconds)
    challenge = build_challenge(
        domain=settings.auth_domain, origin=origin, wallet_address=address,
        nonce=nonce, issued_at=issued, expires_at=expires, action=action,
        session_id=session_ref,
    )
    content_hash = _content_hash(
        address=address, domain=settings.auth_domain, origin=origin, action=action,
        nonce_hash=nonce_hash, issued_at=issued, expires_at=expires, session_ref=session_ref,
    )
    record = AuthNonce(
        address=address, nonce_hash=nonce_hash, message=challenge.message(),
        expires_at=expires, domain=settings.auth_domain, origin=origin, action=action,
        issued_at=issued, content_hash=content_hash, session_ref=session_ref,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return nonce, record


def _fail(detail: str):
    AUTH_FAILURES_TOTAL.labels(kind="wallet").inc()
    raise HTTPException(status_code=401, detail=detail)


def verify_signature(
    session: Session,
    address: str,
    nonce: str,
    signature: str,
    *,
    origin: str | None = None,
    action: str = "sign-in",
) -> tuple[str, UserSession]:
    """Verify a hardened EIP-191 challenge, consume the nonce atomically, and
    rotate to a fresh authenticated session."""
    address = normalize_address(address)
    request_origin = origin or _canonical_origin()
    record = session.exec(select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))).first()
    if record is None or record.address != address or record.used_at is not None:
        _fail("invalid or used nonce")
    if _aware(record.expires_at) <= _now():
        _fail("nonce expired")

    # The persisted row must not have been tampered with.
    expected_content = _content_hash(
        address=record.address, domain=record.domain, origin=record.origin,
        action=record.action, nonce_hash=record.nonce_hash,
        issued_at=_aware(record.issued_at), expires_at=_aware(record.expires_at),
        session_ref=record.session_ref,
    )
    if record.content_hash and record.content_hash != expected_content:
        _fail("challenge content mismatch")

    # Recover the signer over the EXACT signed message.
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct

        recovered = Account.recover_message(
            encode_defunct(text=record.message), signature=signature
        ).lower()
    except Exception as exc:  # noqa: BLE001
        _fail("invalid signature")
        raise HTTPException(status_code=401, detail="invalid signature") from exc

    # Independently confirm every bound field.
    challenge = Challenge(
        domain=record.domain, origin=record.origin, wallet_address=record.address,
        nonce=nonce, issued_at=_aware(record.issued_at or record.created_at),
        expires_at=_aware(record.expires_at), action=record.action,
        session_id=record.session_ref,
    )
    try:
        verify_challenge(
            challenge, expected_domain=settings.auth_domain,
            allowed_origins=frozenset({request_origin}) & allowed_origins(),
            expected_wallet=address, expected_action=action, now=_now(),
            nonce_seen=lambda n: False, recovered_wallet=recovered,
        )
    except ChallengeError as exc:
        _fail(f"challenge rejected: {exc.code}")

    # Consume the nonce ATOMICALLY so simultaneous verification cannot double-spend.
    consumed = session.execute(
        update(AuthNonce)
        .where(AuthNonce.id == record.id, AuthNonce.used_at.is_(None))
        .values(used_at=_now())
    )
    if consumed.rowcount == 0:
        _fail("nonce already consumed")

    # Resolve the authoritative user via the wallet-binding model (any verified
    # wallet resolves the SAME user). First sign-in creates the identity + its
    # ACTIVE primary binding; a wallet already bound to another user is never
    # reassigned.
    from .wallet_binding import ensure_primary_identity

    resolved_user_id = ensure_primary_identity(session, address, _now())

    # A SERVICE principal (a non-human staging operator / server-wallet owner) can
    # NEVER authenticate or receive a frontend session — refuse before minting one,
    # in addition to its non-signable synthetic address. Defense in depth so a
    # service identity can never inherit an authenticated end user's permissions.
    from app.v1.models import User as _User

    _resolved = session.get(_User, resolved_user_id) if resolved_user_id else None
    if _resolved is not None and getattr(_resolved, "is_service_principal", False):
        _fail("service principals cannot authenticate")

    # Session rotation: invalidate any pre-authentication session reference, then
    # mint a fresh authenticated session.
    if record.session_ref:
        revoke_session(session, record.session_ref)

    raw_token = secrets.token_urlsafe(48)
    user_session = UserSession(
        address=address, token_hash=_hash(raw_token),
        expires_at=_now() + timedelta(hours=settings.auth_session_ttl_hours),
    )
    session.add(user_session)
    session.add(AuditEvent(
        actor_address=address, action="auth.login", resource_type="session",
        metadata_json=f'{{"origin":"{record.origin}","action":"{record.action}"}}',
    ))
    session.commit()
    session.refresh(user_session)
    return raw_token, user_session


def verify_add_wallet(
    session: Session,
    *,
    current_user_id: int,
    address: str,
    nonce: str,
    signature: str,
    origin: str | None = None,
) -> "UserWalletBinding":  # type: ignore[name-defined]
    """Verify a fresh signature from a NEW wallet (action='add-wallet') and attach
    it to the current authenticated user. Does NOT mint a session."""
    from .wallet_binding import add_wallet

    address = normalize_address(address)
    request_origin = origin or _canonical_origin()
    record = session.exec(select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))).first()
    if record is None or record.address != address or record.used_at is not None:
        _fail("invalid or used nonce")
    if record.action != "add-wallet":
        _fail("challenge action is not add-wallet")
    if _aware(record.expires_at) <= _now():
        _fail("nonce expired")
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct

        recovered = Account.recover_message(
            encode_defunct(text=record.message), signature=signature
        ).lower()
    except Exception as exc:  # noqa: BLE001
        _fail("invalid signature")
        raise HTTPException(status_code=401, detail="invalid signature") from exc

    challenge = Challenge(
        domain=record.domain, origin=record.origin, wallet_address=record.address,
        nonce=nonce, issued_at=_aware(record.issued_at or record.created_at),
        expires_at=_aware(record.expires_at), action=record.action,
        session_id=record.session_ref,
    )
    try:
        verify_challenge(
            challenge, expected_domain=settings.auth_domain,
            allowed_origins=frozenset({request_origin}) & allowed_origins(),
            expected_wallet=address, expected_action="add-wallet", now=_now(),
            nonce_seen=lambda n: False, recovered_wallet=recovered,
        )
    except ChallengeError as exc:
        _fail(f"challenge rejected: {exc.code}")

    consumed = session.execute(
        update(AuthNonce)
        .where(AuthNonce.id == record.id, AuthNonce.used_at.is_(None))
        .values(used_at=_now())
    )
    if consumed.rowcount == 0:
        _fail("nonce already consumed")

    binding = add_wallet(session, user_id=current_user_id, new_address=address, now=_now())
    session.add(AuditEvent(
        actor_address=address, action="auth.add_wallet", resource_type="wallet_binding",
        resource_id=str(binding.id),
    ))
    session.commit()
    return binding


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



# --- Privy-exchange helpers (main auth path; used by services/privy_exchange.py) ---
def load_valid_nonce(
    session: Session, address: str, nonce: str, *, for_update: bool = False
) -> AuthNonce:
    """Load and validate a single-use nonce for ``address``.

    NO-commit / NO-mutation: does not consume (set ``used_at``), add, flush,
    commit, or rollback -- the caller owns the transaction. Optionally locks the
    row (``for_update``, PostgreSQL only) for the exchange task's serialized
    transaction. Raises ``HTTPException(401)`` with the existing legacy messages
    on an unknown / mismatched / already-used / expired nonce.
    """
    address = normalize_address(address)
    statement = select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))
    if for_update:
        bind = session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            statement = statement.with_for_update()
    record = session.exec(statement).first()
    if record is None or record.address != address or record.used_at is not None:
        raise HTTPException(status_code=401, detail="invalid or used nonce")
    if _aware(record.expires_at) <= _now():
        raise HTTPException(status_code=401, detail="nonce expired")
    return record


def recover_signer(message: str, signature: str, expected_address: str) -> str:
    """Recover the EIP-191 signer of ``message`` and require equality with
    ``expected_address`` (already normalized). Returns the normalized recovered
    address. Performs NO DB work and logs no sensitive values; preserves the
    legacy generic 401 failures ("invalid signature" / "signature does not match
    address").
    """
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct

        recovered = Account.recover_message(
            encode_defunct(text=message), signature=signature
        ).lower()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=401, detail="invalid signature") from exc
    if recovered != expected_address:
        raise HTTPException(status_code=401, detail="signature does not match address")
    return recovered


def build_session_token(address: str) -> tuple[str, UserSession]:
    """Build an opaque Purp session for ``address``: fresh ``token_urlsafe(48)``
    entropy, persisting only its SHA-256 hash, with the existing default scopes
    (model default ``account:read,account:trade``) and ``auth_session_ttl_hours``
    expiry. Returns ``(raw_token, UserSession)`` where the ``UserSession`` is
    UNCOMMITTED and NOT added to any session -- the caller owns the transaction
    (no add/flush/commit/rollback here).
    """
    raw_token = secrets.token_urlsafe(48)
    user_session = UserSession(
        address=address,
        token_hash=_hash(raw_token),
        expires_at=_now() + timedelta(hours=settings.auth_session_ttl_hours),
    )
    return raw_token, user_session
