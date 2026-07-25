"""Phase 6 WS2 Task 4: loopback admin-login state machine.

A CLI running a short-lived loopback HTTP listener drives a human operator
through wallet-signature login without ever handing the browser (or the
network) the resulting admin bearer token:

1. ``POST /auth/admin/login-requests`` -- the CLI registers a pending login,
   supplying only a PKCE ``S256`` challenge and a hash of its own locally
   generated ``state`` (never the plaintext). The server validates the
   loopback ``redirect_uri`` up front so a malicious or malformed target can
   never be persisted.
2. ``POST /auth/admin/login-requests/{id}/approve`` -- the *browser*, already
   holding an ordinary wallet session (`require_wallet_principal`), approves
   the pending request. The wallet is re-checked against the live admin
   allowlist here; every denial (unknown request, expired, wrong wallet,
   not allowlisted) is the same generic message, so this endpoint can never
   be used to probe the allowlist. On success it mints a one-use,
   short-lived exchange code -- only its hash is persisted -- and returns
   the exact loopback redirect target. It never returns an admin token.
3. ``POST /auth/admin/exchange`` -- the CLI's loopback listener receives the
   redirect (with the code), and calls this endpoint with the code, its own
   PKCE verifier, and its own plaintext ``state``. The code is consumed with
   an atomic conditional ``UPDATE ... WHERE consumed_at IS NULL RETURNING``,
   mirroring the proven single-use pattern in ``v1/sse.py`` -- two
   concurrent exchanges of the same code can never both succeed. Only then
   is the admin bearer token minted and returned, exactly once.

Every failure across all three endpoints returns the same non-revealing
body; the caller cannot distinguish "unknown request" from "wrong wallet"
from "expired" from "already used".
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import update
from sqlmodel import Session, select

from ..config import settings
from ..database import get_session
from ..services.auth import Principal, require_wallet_principal
from .admin_auth import AdminPrincipal, require_human_admin
from .admin_credentials import (
    mint_admin_session,
    revoke_admin_session,
    revoke_all_admin_sessions,
)
from .admin_models import AdminLoginRequest
from .errors import ErrorCode, V1Error
from .rate_limit import client_ip_of
from .runtime_auth import get_runtime_rate_limiter

router = APIRouter(prefix="/auth/admin", tags=["admin-auth"])

# One identical denial for every failure in the login state machine, of any
# kind -- callers cannot distinguish "unknown request" from "wrong wallet"
# from "expired" from "already consumed" from "bad PKCE/state".
_DENIED_MESSAGE = "admin login request denied"


def _denied() -> V1Error:
    return V1Error(401, ErrorCode.INVALID_CREDENTIAL, _DENIED_MESSAGE)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _hash_value(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def validate_loopback_redirect(uri: str) -> str:
    """Accept only ``http://127.0.0.1:<port>/<settings.admin_callback_path>``.

    Everything else -- ``localhost``, ``0.0.0.0``, ``[::1]``, any other host
    or IP, ``https``, a wildcard/omitted port, a fragment, a query string,
    embedded user-info, or the wrong path -- is rejected. This is
    deliberately stricter than a general redirect-URI allowlist: the admin
    CLI's loopback listener is the *only* legitimate destination, ever. A
    query string is rejected outright (not merely ignored) because the
    ``?code=`` exchange-code query parameter is appended to this exact URI
    later in ``approve_login_request`` -- an accepted incoming query string
    would produce a malformed, ambiguous redirect target (e.g.
    ``...callback?x=1?code=...``).
    """
    parsed = urlsplit(uri or "")
    if parsed.scheme != "http":
        raise _invalid_redirect()
    if parsed.username is not None or parsed.password is not None:
        raise _invalid_redirect()
    if parsed.fragment:
        raise _invalid_redirect()
    if parsed.query:
        raise _invalid_redirect()
    if parsed.hostname != "127.0.0.1":
        raise _invalid_redirect()
    if parsed.port is None:
        raise _invalid_redirect()
    expected_path = "/" + settings.admin_callback_path.strip("/")
    if parsed.path != expected_path:
        raise _invalid_redirect()
    return uri


def _invalid_redirect() -> V1Error:
    return V1Error(400, ErrorCode.VALIDATION_ERROR, "redirect_uri must be a loopback admin callback URI")


class CreateLoginRequestBody(BaseModel):
    redirect_uri: str
    state_hash: str
    pkce_challenge: str
    pkce_method: str = "S256"


class ExchangeBody(BaseModel):
    request_id: str
    code: str
    code_verifier: str
    state: str


@router.post("/login-requests")
def create_login_request(
    body: CreateLoginRequestBody,
    session: Session = Depends(get_session),
) -> dict:
    if body.pkce_method != "S256":
        raise V1Error(400, ErrorCode.VALIDATION_ERROR, "pkce_method must be S256")
    if not body.state_hash or not body.pkce_challenge:
        raise V1Error(400, ErrorCode.VALIDATION_ERROR, "state_hash and pkce_challenge are required")
    redirect_uri = validate_loopback_redirect(body.redirect_uri)

    now = _now()
    request_id = "admlrq_" + secrets.token_urlsafe(24)
    record = AdminLoginRequest(
        request_id=request_id,
        pkce_challenge=body.pkce_challenge,
        pkce_method="S256",
        redirect_uri=redirect_uri,
        state_hash=body.state_hash,
        created_at=now,
        expires_at=now + timedelta(seconds=settings.admin_login_request_ttl_seconds),
        status="pending",
    )
    session.add(record)
    session.commit()
    return {"request_id": request_id, "expires_at": record.expires_at}


@router.post("/login-requests/{request_id}/approve")
def approve_login_request(
    request: Request,
    request_id: str,
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
    limiter: Any = Depends(get_runtime_rate_limiter),
) -> dict:
    """Approve a pending login request from the browser's wallet session.

    Never returns an admin bearer token -- only the loopback redirect target
    carrying the one-use exchange code. Every rejection path (unknown
    request, wrong status, expired, or a wallet that is not on the live
    allowlist) returns the exact same generic denial.

    The global `mutation_rate_limit` middleware keys on `ip:path`; because
    this path embeds `request_id`, every distinct pending request would
    otherwise get its own budget, defeating a strict per-IP limit on
    approve. This explicit limiter is keyed on the caller's IP alone
    (`admin-approve:{ip}`), so it stays strict across any number of distinct
    request_ids from the same caller.
    """
    limiter.hit(
        f"admin-approve:{client_ip_of(request)}",
        limit=settings.admin_login_rate_limit_per_minute,
        window_seconds=60,
    )
    now = _now()
    record = session.get(AdminLoginRequest, request_id)
    wallet = principal.address.lower()

    if (
        record is None
        or record.status != "pending"
        or _as_utc(record.expires_at) <= now
        or wallet not in settings.admin_address_list
    ):
        raise _denied()

    code = secrets.token_urlsafe(32)
    record.exchange_code_hash = _hash_value(code)
    record.exchange_code_expires_at = now + timedelta(seconds=settings.admin_exchange_code_ttl_seconds)
    record.status = "approved"
    record.approved_at = now
    record.approving_wallet = wallet
    session.add(record)
    session.commit()

    redirect_target = f"{record.redirect_uri}?code={code}"
    return {"redirect_target": redirect_target}


@router.post("/exchange")
def exchange(
    body: ExchangeBody,
    session: Session = Depends(get_session),
) -> dict:
    """Redeem a one-use exchange code for an admin bearer token.

    Validation (state hash, PKCE challenge, code hash, expiry) happens
    first so a mismatched state/verifier never burns a still-valid code.
    Only the final consumption step is the atomic, single-use
    ``UPDATE ... WHERE consumed_at IS NULL RETURNING`` -- the same technique
    ``v1/sse.py`` uses for stream tickets -- so two concurrent exchanges of
    the same code can never both succeed.
    """
    now = _now()
    code_hash = _hash_value(body.code)

    record = session.exec(
        select(AdminLoginRequest).where(AdminLoginRequest.request_id == body.request_id)
    ).first()
    if record is None:
        raise _denied()
    if record.status != "approved" or record.consumed_at is not None:
        raise _denied()
    if not record.exchange_code_hash or not hmac.compare_digest(record.exchange_code_hash, code_hash):
        raise _denied()
    if record.exchange_code_expires_at is None or _as_utc(record.exchange_code_expires_at) <= now:
        raise _denied()
    if not hmac.compare_digest(record.state_hash or "", _hash_value(body.state)):
        raise _denied()
    challenge = _b64url(hashlib.sha256(body.code_verifier.encode()).digest())
    if not hmac.compare_digest(challenge, record.pkce_challenge or ""):
        raise _denied()

    row = session.exec(
        update(AdminLoginRequest)
        .where(
            AdminLoginRequest.request_id == body.request_id,
            AdminLoginRequest.exchange_code_hash == code_hash,
            AdminLoginRequest.consumed_at.is_(None),
        )
        .values(consumed_at=now, status="consumed")
        .returning(AdminLoginRequest.approving_wallet)
        .execution_options(synchronize_session=False)
    ).first()
    if row is None:
        session.rollback()
        raise _denied()
    session.commit()

    wallet = row._mapping["approving_wallet"]
    if not wallet:
        raise _denied()

    token, admin_session = mint_admin_session(
        session, wallet_address=wallet, exchange_request_id=body.request_id, now=now,
    )
    return {"admin_token": token, "expires_at": admin_session.expires_at}


@router.post("/logout", status_code=204)
def admin_logout(
    principal: AdminPrincipal = Depends(require_human_admin),
    session: Session = Depends(get_session),
) -> Response:
    if principal.admin_session_id is not None:
        revoke_admin_session(session, principal.admin_session_id)
    return Response(status_code=204)


@router.post("/logout-all", status_code=204)
def admin_logout_all(
    principal: AdminPrincipal = Depends(require_human_admin),
    session: Session = Depends(get_session),
) -> Response:
    if principal.wallet_address:
        revoke_all_admin_sessions(session, principal.wallet_address)
    return Response(status_code=204)
