"""Privy exchange orchestration.

Verifies the Privy access + identity tokens and the linked-wallet association,
then reuses the shared auth primitives (nonce load / EIP-191 recovery / opaque
session mint) inside a single serialized transaction that resolves the
one-primary-wallet-per-DID binding WITHOUT poisoning the transaction (dialect
`INSERT ... ON CONFLICT DO NOTHING`, savepoint fallback).

All failures surface as `PrivyExchangeError`, which carries ONLY fixed values
(status, public code, public message, internal reason). No token, DID/`sub`,
`sid`, signature, wallet address, raw JWT error, or raw DB error is ever exposed
or logged by this module.
"""
from __future__ import annotations

import json

from fastapi import HTTPException
from sqlmodel import Session, select

from ..models import AuditEvent, PrivyIdentity, UserSession
from . import privy
from .auth import (
    _now,
    build_session_token,
    load_valid_nonce,
    normalize_address,
    recover_signer,
)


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


def _insert_binding_non_poisoning(session: Session, did: str, address: str) -> None:
    """Insert the (DID, primary wallet) binding without raising on a PK / UNIQUE
    conflict, so a business conflict never aborts the outer transaction.

    Postgres / SQLite use their native ``INSERT ... ON CONFLICT DO NOTHING``
    (bare form, covering both the ``privy_user_id`` PK and the
    ``primary_wallet_address`` UNIQUE constraint). Any other dialect falls back to
    a SAVEPOINT so a constraint violation rolls back only the savepoint.
    """
    now = _now()
    values = {
        "privy_user_id": did,
        "primary_wallet_address": address,
        "created_at": now,
        "updated_at": now,
        "last_verified_at": now,
    }
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        session.execute(pg_insert(PrivyIdentity.__table__).values(**values).on_conflict_do_nothing())
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        session.execute(sqlite_insert(PrivyIdentity.__table__).values(**values).on_conflict_do_nothing())
    else:  # pragma: no cover - non-primary dialects use a savepoint fallback
        from sqlalchemy.exc import IntegrityError

        try:
            with session.begin_nested():
                session.add(PrivyIdentity(**values))
        except IntegrityError:
            pass


def exchange_privy_session(
    session: Session,
    *,
    address: str,
    nonce: str,
    signature: str,
    access_token: str,
    identity_token: str,
) -> tuple[str, UserSession]:
    # ---------------- pre-transaction verification (NO DB writes) ----------------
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

    try:
        linked_eth = privy.ethereum_linked_wallets(identity_claims)
    except privy.PrivyAuthError:
        raise _auth_failed() from None
    if addr not in linked_eth:
        raise _auth_failed()

    # ---------------- serialized transaction (nonce lock -> bind -> commit) -------
    try:
        record = load_valid_nonce(session, addr, nonce, for_update=True)  # locks row on PG
    except HTTPException:
        session.rollback()  # release any lock; nonce stays unused
        raise _auth_failed() from None
    try:
        recover_signer(record.message, signature, record.address)
    except HTTPException:
        session.rollback()  # release lock; nonce stays unused
        raise _auth_failed() from None

    # Crypto valid: from here the nonce is consumed for BOTH success (200) and the
    # normal business conflict (409); only an unexpected DB failure rolls back.
    try:
        record.used_at = _now()
        session.add(record)

        _insert_binding_non_poisoning(session, did, addr)

        # Authoritative read of the resulting bindings.
        bound = session.get(PrivyIdentity, did)
        wallet_owner = session.exec(
            select(PrivyIdentity).where(PrivyIdentity.primary_wallet_address == addr)
        ).first()
        is_match = (
            bound is not None
            and bound.primary_wallet_address == addr
            and (wallet_owner is None or wallet_owner.privy_user_id == did)
        )

        if not is_match:
            # Distinguish the two causes in the SERVER-SIDE audit only, using fixed
            # sanitized codes. The public 409 is IDENTICAL for both cases (see
            # `_mismatch()`), so no wallet-ownership oracle is exposed. The metadata
            # carries only the fixed reason -- no DID, wallet, sid, token, or signature.
            if bound is not None and bound.primary_wallet_address != addr:
                reason = "did_bound_other_wallet"   # this Privy DID already bound to another wallet
            else:
                reason = "wallet_bound_elsewhere"   # selected wallet already bound to another Privy DID
            session.add(
                AuditEvent(
                    actor_address=addr,
                    action="auth.privy.primary_mismatch",
                    resource_type="session",
                    metadata_json=json.dumps({"reason": reason}, separators=(",", ":")),
                )
            )
            session.commit()  # durably consume the nonce + record the audit
            raise _mismatch()

        # MATCH: refresh binding timestamps, mint the session, audit, commit.
        now = _now()
        bound.updated_at = now
        bound.last_verified_at = now
        session.add(bound)
        raw_token, user_session = build_session_token(addr)
        session.add(user_session)
        session.add(
            AuditEvent(actor_address=addr, action="auth.privy.login", resource_type="session")
        )
        session.commit()
        session.refresh(user_session)
        return raw_token, user_session
    except PrivyExchangeError:
        raise
    except Exception:  # unexpected DB failure: full rollback, nonce unused, retryable
        session.rollback()
        raise _service_unavailable() from None
