"""Privy -> Purp session exchange (Plan 6A hybrid login, staging auth-only).

Verifies the Privy access + identity tokens and the linked-wallet association,
then validates the hardened Purp EIP-191 challenge and mints an opaque Purp
session INSIDE a single transaction that also resolves the one-primary-wallet-
per-DID binding (environment-scoped) WITHOUT poisoning the transaction
(``INSERT ... ON CONFLICT DO NOTHING`` + authoritative re-read; savepoint
fallback for other dialects).

This module deliberately DOES NOT modify plan-6a's ``verify_signature`` (the
working ``/auth/verify`` path). It reuses plan-6a's proven low-level primitives
(``AuthNonce`` load, ``content_hash`` challenge check, EIP-191 recovery, the
atomic ``used_at`` consume, ``verify_challenge``, session mint) so the crypto
semantics are identical, and adds the Privy-identity binding on top.

All failures surface as ``PrivyExchangeError``, which carries ONLY fixed values
(status, public code, public message, internal reason). No token, DID/``sub``,
``sid``, signature, wallet address, raw JWT error, or raw DB error is ever
exposed or logged by this module.
"""
from __future__ import annotations

import json
import secrets
from datetime import timedelta

from sqlalchemy import update
from sqlmodel import Session, select

from ..config import settings
from ..models import AuditEvent, AuthNonce, PrivyAuthIdentity, UserSession
from . import privy
from .auth import (
    _aware,
    _canonical_origin,
    _content_hash,
    _hash,
    _now,
    allowed_origins,
    normalize_address,
    revoke_session,
)
from .auth_challenge import Challenge, ChallengeError, verify_challenge


class PrivyExchangeError(Exception):
    """Sanitized domain exception for the Privy exchange.

    Carries only fixed values: HTTP ``status_code``, public ``code``, public
    ``message`` (generic), and an internal ``reason`` code. It NEVER holds a
    token, DID/``sub``, ``sid``, signature, wallet address, raw JWT text, or DB
    error text.
    """

    def __init__(self, status_code: int, code: str, message: str, reason: str):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.reason = reason
        super().__init__(message)


def _invalid_request() -> PrivyExchangeError:
    return PrivyExchangeError(400, "INVALID_REQUEST", "invalid request", "invalid_address_shape")


def _auth_failed() -> PrivyExchangeError:
    # Single canonical public 401 message for every authentication failure.
    return PrivyExchangeError(401, "AUTHENTICATION_FAILED", "Authentication failed", "authentication_failed")


def _mismatch() -> PrivyExchangeError:
    return PrivyExchangeError(409, "PRIMARY_WALLET_MISMATCH", "primary wallet mismatch", "primary_wallet_mismatch")


def _service_unavailable() -> PrivyExchangeError:
    return PrivyExchangeError(
        503, "AUTH_SERVICE_UNAVAILABLE", "authentication service unavailable", "auth_service_unavailable"
    )


def _recover_signer(message: str, signature: str) -> str:
    """Recover the EIP-191 signer over the EXACT signed message (lowercased).

    Raises ``PrivyExchangeError`` (401) on any malformed signature; never leaks
    the underlying eth_account exception text.
    """
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct

        return Account.recover_message(
            encode_defunct(text=message), signature=signature
        ).lower()
    except Exception:  # noqa: BLE001 - sanitize; never surface recovery internals
        raise _auth_failed() from None


def _insert_binding_non_poisoning(
    session: Session, environment: str, did: str, address: str, privy_session_id: str | None
) -> None:
    """Insert the (environment, DID, primary wallet) binding without raising on a
    UNIQUE conflict, so a business conflict never aborts the outer transaction.

    Postgres / SQLite use their native ``INSERT ... ON CONFLICT DO NOTHING`` (bare
    form, covering BOTH the ``(environment, privy_user_id)`` and
    ``(environment, primary_wallet_address)`` unique constraints). Any other
    dialect falls back to a SAVEPOINT so a constraint violation rolls back only the
    savepoint.
    """
    now = _now()
    values = {
        "environment": environment,
        "privy_user_id": did,
        "primary_wallet_address": address,
        "privy_session_id": privy_session_id,
        "created_at": now,
        "updated_at": now,
        "last_verified_at": now,
    }
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        session.execute(pg_insert(PrivyAuthIdentity.__table__).values(**values).on_conflict_do_nothing())
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        session.execute(sqlite_insert(PrivyAuthIdentity.__table__).values(**values).on_conflict_do_nothing())
    else:  # pragma: no cover - non-primary dialects use a savepoint fallback
        from sqlalchemy.exc import IntegrityError

        try:
            with session.begin_nested():
                session.add(PrivyAuthIdentity(**values))
        except IntegrityError:
            pass


def _binding_for_did(session: Session, environment: str, did: str) -> PrivyAuthIdentity | None:
    return session.exec(
        select(PrivyAuthIdentity).where(
            PrivyAuthIdentity.environment == environment,
            PrivyAuthIdentity.privy_user_id == did,
        )
    ).first()


def _binding_for_wallet(session: Session, environment: str, address: str) -> PrivyAuthIdentity | None:
    return session.exec(
        select(PrivyAuthIdentity).where(
            PrivyAuthIdentity.environment == environment,
            PrivyAuthIdentity.primary_wallet_address == address,
        )
    ).first()


def exchange_privy_session(
    session: Session,
    *,
    address: str,
    nonce: str,
    signature: str,
    access_token: str,
    identity_token: str,
    origin: str | None = None,
    action: str = "sign-in",
) -> tuple[str, UserSession]:
    environment = settings.environment

    # ---------------- pre-transaction verification (NO DB writes) ----------------
    from fastapi import HTTPException

    try:
        addr = normalize_address(address)
    except HTTPException:
        raise _invalid_request() from None  # malformed address shape -> 400

    try:
        access_claims = privy.verify_access_token(access_token)
        identity_claims = privy.verify_identity_token(identity_token)
    except privy.PrivyAuthError:
        raise _auth_failed() from None

    did = access_claims.get("sub")
    if not did or did != identity_claims.get("sub"):
        raise _auth_failed()
    # If the identity token carries a sid, it must match the access sid.
    identity_sid = identity_claims.get("sid")
    if identity_sid is not None and identity_sid != access_claims.get("sid"):
        raise _auth_failed()
    access_sid = access_claims.get("sid")

    try:
        linked_eth = privy.ethereum_linked_wallets(identity_claims)
    except privy.PrivyAuthError:
        raise _auth_failed() from None
    if addr not in linked_eth:
        raise _auth_failed()

    # ---------------- serialized transaction (challenge -> consume -> bind) -------
    request_origin = origin or _canonical_origin()

    # Load the hardened challenge nonce; validate binding, freshness, integrity.
    record = session.exec(select(AuthNonce).where(AuthNonce.nonce_hash == _hash(nonce))).first()
    if record is None or record.address != addr or record.used_at is not None:
        session.rollback()
        raise _auth_failed()
    if _aware(record.expires_at) <= _now():
        session.rollback()
        raise _auth_failed()
    expected_content = _content_hash(
        address=record.address, domain=record.domain, origin=record.origin,
        action=record.action, nonce_hash=record.nonce_hash,
        issued_at=_aware(record.issued_at), expires_at=_aware(record.expires_at),
        session_ref=record.session_ref,
    )
    if record.content_hash and record.content_hash != expected_content:
        session.rollback()
        raise _auth_failed()

    # Recover the signer over the EXACT signed message and independently confirm
    # every bound challenge field (domain, origin, wallet, action, expiry).
    recovered = _recover_signer(record.message, signature)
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
            expected_wallet=addr, expected_action=action, now=_now(),
            nonce_seen=lambda n: False, recovered_wallet=recovered,
        )
    except ChallengeError:
        session.rollback()
        raise _auth_failed() from None

    # Crypto valid. Consume the nonce ATOMICALLY: from here it is spent for BOTH
    # success (200) and the normal business conflict (409); only an unexpected DB
    # failure rolls back and leaves it unused.
    try:
        consumed = session.execute(
            update(AuthNonce)
            .where(AuthNonce.id == record.id, AuthNonce.used_at.is_(None))
            .values(used_at=_now())
        )
        if consumed.rowcount == 0:
            session.rollback()
            raise _auth_failed()  # concurrent/replay: another attempt consumed it

        _insert_binding_non_poisoning(session, environment, did, addr, access_sid)

        bound = _binding_for_did(session, environment, did)
        wallet_owner = _binding_for_wallet(session, environment, addr)

        # Disabled identity -> authentication rejected (nonce already consumed).
        if bound is not None and bound.disabled_at is not None:
            session.add(AuditEvent(
                actor_address=addr, action="auth.privy.disabled", resource_type="session",
                metadata_json=json.dumps({"environment": environment}, separators=(",", ":")),
            ))
            session.commit()
            raise _auth_failed()

        is_match = (
            bound is not None
            and bound.primary_wallet_address == addr
            and (wallet_owner is None or wallet_owner.privy_user_id == did)
        )
        if not is_match:
            # Server-side audit distinguishes the two causes with FIXED codes; the
            # public 409 is IDENTICAL for both (no wallet-ownership oracle). The
            # metadata carries only the fixed reason + environment -- no DID,
            # wallet, sid, token, or signature.
            if bound is not None and bound.primary_wallet_address != addr:
                reason = "did_bound_other_wallet"
            else:
                reason = "wallet_bound_elsewhere"
            session.add(AuditEvent(
                actor_address=addr, action="auth.privy.primary_mismatch", resource_type="session",
                metadata_json=json.dumps({"reason": reason, "environment": environment}, separators=(",", ":")),
            ))
            session.commit()
            raise _mismatch()

        # MATCH: refresh binding, resolve the wallet-user identity, mint session.
        now = _now()
        bound.updated_at = now
        bound.last_verified_at = now
        if access_sid and not bound.privy_session_id:
            bound.privy_session_id = access_sid
        session.add(bound)

        # Resolve/create the wallet -> user identity so the minted session maps to
        # a user (parity with verify_signature; required by /auth/wallets & /me).
        from .wallet_binding import ensure_primary_identity

        ensure_primary_identity(session, addr, now)

        # Session rotation: invalidate any pre-auth session reference, then mint.
        if record.session_ref:
            revoke_session(session, record.session_ref)
        raw_token = secrets.token_urlsafe(48)
        user_session = UserSession(
            address=addr, token_hash=_hash(raw_token),
            expires_at=now + timedelta(hours=settings.auth_session_ttl_hours),
        )
        session.add(user_session)
        session.add(AuditEvent(
            actor_address=addr, action="auth.privy.login", resource_type="session",
        ))
        session.commit()
        session.refresh(user_session)
        return raw_token, user_session
    except PrivyExchangeError:
        raise
    except Exception:  # unexpected DB failure: full rollback, nonce unused, retryable
        session.rollback()
        raise _service_unavailable() from None
