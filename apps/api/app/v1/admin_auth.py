"""Phase 6 WS2: three explicit admin dependencies.

Two distinct kinds of admin authority exist and must never be conflated:

- **Machine admin** -- a shared, deployment-wide secret (``X-Admin-Token``)
  used by cron/CLI/automation. It identifies *a* trusted caller, never a
  specific human.
- **Human admin** -- a wallet-signed :class:`~app.v1.admin_models.AdminSession`
  bearer token (``Authorization: Bearer purp_adm_...``), resolved via
  :func:`app.v1.admin_credentials.resolve_admin_session` and re-checked
  against the live ``settings.admin_address_list`` allowlist on every call --
  authority is withdrawn immediately if the wallet leaves the allowlist,
  independent of the session's own expiry.

This module intentionally replaces the old ambiguous pattern where
``services.auth.require_principal`` could silently mint an admin
``Principal`` from either credential with no way for a caller (or an
endpoint) to know which kind of admin, if either, was actually presented.
Every failure here is deliberately non-revealing: the same generic 401 is
raised whether the credential is missing, malformed, expired, revoked, or a
wallet that was never (or is no longer) on the allowlist. Disclosing *which*
of these was true would hand an attacker a free oracle for enumerating valid
admin sessions or the allowlist itself.
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from typing import Literal

from fastapi import Depends, Header, HTTPException
from sqlmodel import Session

from ..config import settings
from ..database import get_session
from .admin_credentials import resolve_admin_session
from .errors import V1Error
from .observability.metrics import ADMIN_AUTH_FAILURES_TOTAL

# Never the raw token -- a bounded, fixed label identifying the credential
# *kind*, safe to log or surface in an audit trail.
MACHINE_ADMIN_LABEL = "machine_admin"

_ADMIN_DENIED_DETAIL = "admin authentication failed"


def _admin_denied(principal_type: str = "none") -> HTTPException:
    """One identical denial for every admin-auth failure, of any kind.

    A fresh exception is constructed each call, but the status code and
    detail are always exactly this -- callers cannot distinguish "wrong
    machine token" from "expired admin session" from "wallet not
    allowlisted" from "no credential at all". The metric label is internal
    observability only, never surfaced on the response, so recording which
    credential *kind* was attempted (bounded to the D4 `principal_type` set
    {"machine_admin", "human_admin", "none"} -- "none" covering both "no
    credential presented" and "both credentials presented at once", since
    neither resolves to a distinguishable admin identity) does not weaken
    the non-revealing response contract.
    """
    ADMIN_AUTH_FAILURES_TOTAL.labels(principal_type=principal_type).inc()
    return HTTPException(status_code=401, detail=_ADMIN_DENIED_DETAIL)


@dataclass(frozen=True)
class AdminPrincipal:
    """One normalized admin identity, regardless of which credential kind authenticated it."""

    principal_type: Literal["human_admin", "machine_admin"]
    actor_id: str
    wallet_address: str | None
    machine_key_label: str | None
    admin_session_id: int | None


def require_machine_admin(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> AdminPrincipal:
    """Authenticate the shared deployment-wide admin token, constant-time.

    Unset ``admin_token`` disables this path entirely (503) -- the same
    fail-closed default as the pre-existing ``main.require_admin`` gate this
    supersedes. A missing, empty, or mismatched header is the identical
    non-revealing 401 as every other admin-auth failure.
    """
    if not settings.admin_token:
        raise HTTPException(status_code=503, detail="admin endpoint disabled (no token configured)")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, settings.admin_token):
        raise _admin_denied(MACHINE_ADMIN_LABEL)
    return AdminPrincipal(
        principal_type="machine_admin",
        actor_id=MACHINE_ADMIN_LABEL,
        wallet_address=None,
        machine_key_label=MACHINE_ADMIN_LABEL,
        admin_session_id=None,
    )


def require_human_admin(
    authorization: str | None = Header(default=None),
    session: Session = Depends(get_session),
) -> AdminPrincipal:
    """Authenticate a wallet-signed AdminSession bearer token.

    Resolution is indexed-prefix lookup plus constant-time secret comparison
    (``resolve_admin_session``); the resolved wallet is then re-checked
    against the *live* allowlist -- an address removed from
    ``admin_addresses`` loses authority immediately, even mid-session.
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise _admin_denied("human_admin")
    raw = authorization.split(" ", 1)[1].strip()
    if not raw:
        raise _admin_denied("human_admin")
    try:
        record = resolve_admin_session(session, raw)
    except V1Error:
        # Malformed token shape (fails the purp_adm_ pattern) or an
        # unavailable pepper -- both are the same non-revealing denial here.
        raise _admin_denied("human_admin")
    if record is None:
        raise _admin_denied("human_admin")
    wallet = record.wallet_address.lower()
    if wallet not in settings.admin_address_list:
        raise _admin_denied("human_admin")
    return AdminPrincipal(
        principal_type="human_admin",
        actor_id=wallet,
        wallet_address=wallet,
        machine_key_label=None,
        admin_session_id=record.id,
    )


def require_admin_principal(
    authorization: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    session: Session = Depends(get_session),
) -> AdminPrincipal:
    """Accept either machine or human admin credentials -- never both at once.

    Presenting both an ``X-Admin-Token`` and an admin ``Authorization:
    Bearer`` header is rejected outright (not resolved by precedence): a
    caller with two credentials on one request is exactly the ambiguity this
    replaces the old shared ``Principal(is_admin=True)`` path to eliminate.
    """
    has_machine_attempt = bool(x_admin_token)
    has_bearer_attempt = bool(authorization) and authorization.lower().startswith("bearer ")
    if has_machine_attempt and has_bearer_attempt:
        raise _admin_denied()
    if has_machine_attempt:
        return require_machine_admin(x_admin_token=x_admin_token)
    if has_bearer_attempt:
        return require_human_admin(authorization=authorization, session=session)
    raise _admin_denied()
