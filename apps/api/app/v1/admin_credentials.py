"""Admin bearer-token format, versioned admin pepper, and AdminSession service.

Mirrors ``v1/credentials.py``'s runtime-key lifecycle, but for the *human*
admin login flow: a dedicated, versioned pepper (never the agent-key pepper)
hashes an opaque secret, and resolution is a single indexed lookup on
``token_prefix`` followed by a constant-time comparison -- never a full-table
scan over every session.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Mapping

from sqlmodel import Session, select

from .admin_models import AdminSession
from .errors import ErrorCode, V1Error


ADMIN_TOKEN_PATTERN = re.compile(r"^purp_adm_([A-Za-z0-9_-]{11})_([A-Za-z0-9_-]{43})$")


@dataclass(frozen=True)
class ParsedAdminToken:
    prefix: str
    secret: str


@dataclass(frozen=True)
class GeneratedAdminToken:
    plaintext: str
    prefix: str
    token_hash: str
    pepper_version: int


@dataclass(frozen=True)
class AdminPepperRegistry:
    """Versioned admin-session pepper registry. Fails closed when unavailable.

    Unlike the runtime-key ``PepperRegistry``, both accessors raise the same
    503 -- an admin session can never be minted or verified against a silent,
    unpeppered hash, so "missing pepper" is always a service-unavailable
    condition, not a 401 the caller could mistake for a bad token.
    """

    current_version: int
    secrets: Mapping[int, bytes]

    @property
    def current_secret(self) -> bytes:
        secret = self.secrets.get(self.current_version)
        if not secret:
            raise V1Error(503, ErrorCode.INVALID_CREDENTIAL, "Admin session pepper is unavailable")
        return secret

    def secret_for(self, version: int | None) -> bytes:
        if version is None or version not in self.secrets or not self.secrets[version]:
            raise V1Error(503, ErrorCode.INVALID_CREDENTIAL, "Admin session pepper is unavailable")
        return self.secrets[version]


def _base64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _default_registry() -> AdminPepperRegistry:
    from ..config import settings

    return settings.admin_pepper_registry


def parse_admin_token(raw: str) -> ParsedAdminToken:
    match = ADMIN_TOKEN_PATTERN.fullmatch(raw or "")
    if match is None:
        raise V1Error(401, ErrorCode.INVALID_CREDENTIAL, "Admin token format is invalid")
    prefix, secret = match.groups()
    return ParsedAdminToken(prefix=prefix, secret=secret)


def hash_admin_secret(
    secret: str,
    *,
    pepper_version: int | None = None,
    registry: AdminPepperRegistry | None = None,
) -> str:
    registry = registry or _default_registry()
    key = registry.current_secret if pepper_version is None else registry.secret_for(pepper_version)
    return hmac.new(key, secret.encode(), hashlib.sha256).hexdigest()


def generate_admin_token(*, registry: AdminPepperRegistry | None = None) -> GeneratedAdminToken:
    registry = registry or _default_registry()
    prefix = _base64url(secrets.token_bytes(8))
    secret = _base64url(secrets.token_bytes(32))
    plaintext = f"purp_adm_{prefix}_{secret}"
    token_hash = hash_admin_secret(secret, pepper_version=registry.current_version, registry=registry)
    return GeneratedAdminToken(
        plaintext=plaintext,
        prefix=prefix,
        token_hash=token_hash,
        pepper_version=registry.current_version,
    )


def mint_admin_session(
    session: Session,
    *,
    wallet_address: str,
    exchange_request_id: str | None,
    client_label: str | None = None,
    now: datetime | None = None,
    registry: AdminPepperRegistry | None = None,
) -> tuple[str, AdminSession]:
    from ..config import settings

    now = _as_utc(now) if now is not None else _now()
    generated = generate_admin_token(registry=registry)
    record = AdminSession(
        token_prefix=generated.prefix,
        token_hash=generated.token_hash,
        pepper_version=generated.pepper_version,
        wallet_address=wallet_address,
        created_at=now,
        expires_at=now + timedelta(minutes=settings.admin_session_ttl_minutes),
        revoked_at=None,
        last_used_at=None,
        purpose="human_admin_cli",
        exchange_request_id=exchange_request_id,
        client_label=client_label or "",
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return generated.plaintext, record


def resolve_admin_session(
    session: Session,
    raw_token: str,
    *,
    now: datetime | None = None,
    registry: AdminPepperRegistry | None = None,
) -> AdminSession | None:
    """Resolve a bearer token to its live AdminSession, or ``None``.

    Looks up the *indexed* ``token_prefix`` column only -- a single row, never
    a scan over every session -- then verifies the secret with a
    constant-time comparison before checking expiry/revocation.
    """
    parsed = parse_admin_token(raw_token)
    now = _as_utc(now) if now is not None else _now()

    record = session.exec(
        select(AdminSession).where(AdminSession.token_prefix == parsed.prefix)
    ).first()
    if record is None:
        return None

    candidate = hash_admin_secret(parsed.secret, pepper_version=record.pepper_version, registry=registry)
    if not hmac.compare_digest(candidate, record.token_hash):
        return None

    if record.revoked_at is not None:
        return None
    if _as_utc(record.expires_at) <= now:
        return None

    record.last_used_at = now
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


def revoke_admin_session(
    session: Session,
    session_id: int,
    *,
    now: datetime | None = None,
) -> AdminSession | None:
    record = session.get(AdminSession, session_id)
    if record is None:
        return None
    if record.revoked_at is None:
        record.revoked_at = _as_utc(now) if now is not None else _now()
        session.add(record)
        session.commit()
        session.refresh(record)
    return record


def revoke_all_admin_sessions(
    session: Session,
    wallet_address: str,
    *,
    now: datetime | None = None,
) -> int:
    when = _as_utc(now) if now is not None else _now()
    records = session.exec(
        select(AdminSession).where(
            AdminSession.wallet_address == wallet_address,
            AdminSession.revoked_at.is_(None),
        )
    ).all()
    count = 0
    for record in records:
        record.revoked_at = when
        session.add(record)
        count += 1
    if count:
        session.commit()
    return count
