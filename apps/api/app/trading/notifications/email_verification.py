"""Email verification — single-use, hashed-token, expiring (Plan 4).

Hard invariants enforced here:

* The raw verification token is **never** persisted; only ``sha256`` hashes of
  the token and of the email address are stored (:func:`hash_token`,
  :func:`hash_email`), so lookups are hash-to-hash.
* A token verifies **at most once** (single-use / replay protection): once a
  record leaves ``PENDING`` it can never verify again.
* Verification is rejected for expired, revoked, or bounced records.
* Repeated verify calls are attempt rate-limited via the record's ``attempts``
  counter against a configurable cap.
"""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlmodel import Session, select

from app.trading.models.notifications import EmailVerification

# Status constants (mirror the model CHECK constraint).
PENDING = "PENDING"
VERIFIED = "VERIFIED"
EXPIRED = "EXPIRED"
BOUNCED = "BOUNCED"
REVOKED = "REVOKED"

DEFAULT_MAX_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Outcome of a verify attempt. ``ok`` is the single source of truth."""

    ok: bool
    status: str
    reason: str


def _as_aware(dt: datetime) -> datetime:
    """Coerce a datetime to UTC-aware (SQLite reads back tz-naive values)."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def hash_token(raw: str) -> str:
    """Return the stable ``sha256`` hex digest used to store and look up a token."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def hash_email(raw: str) -> str:
    """Return the ``sha256`` hex digest of a normalized email address."""
    return hashlib.sha256(raw.strip().lower().encode("utf-8")).hexdigest()


def issue_verification(
    session: Session,
    *,
    user_id: int,
    environment: str,
    email: str,
    token: str,
    expires_at: datetime,
    now: datetime,
) -> EmailVerification:
    """Persist a new PENDING verification, storing only hashes of token/email."""
    record = EmailVerification(
        environment=environment,
        user_id=user_id,
        email_hash=hash_email(email),
        token_hash=hash_token(token),
        status=PENDING,
        expires_at=expires_at,
        attempts=0,
        created_at=now,
        updated_at=now,
    )
    session.add(record)
    session.flush()
    return record


def verify(
    session: Session,
    *,
    user_id: int,
    environment: str,
    token: str,
    now: datetime,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> VerificationResult:
    """Verify a token against the user's active PENDING record.

    Rejects (without ever verifying) expired, replayed/already-used, revoked,
    bounced, and rate-limited attempts; on success flips the record to
    ``VERIFIED`` and stamps ``verified_at``.
    """
    record = session.exec(
        select(EmailVerification)
        .where(
            EmailVerification.user_id == user_id,
            EmailVerification.environment == environment,
            EmailVerification.status == PENDING,
        )
        .order_by(EmailVerification.created_at.desc())  # type: ignore[attr-defined]
    ).first()

    if record is None:
        # No PENDING record: either never issued, already used, or terminal.
        return VerificationResult(False, "", "no pending verification")

    if _as_aware(now) >= _as_aware(record.expires_at):
        record.status = EXPIRED
        record.updated_at = now
        session.add(record)
        session.flush()
        return VerificationResult(False, EXPIRED, "verification expired")

    if record.attempts >= max_attempts:
        return VerificationResult(False, PENDING, "attempt rate limit exceeded")

    # Count this attempt before comparing so a wrong guess is rate-limited.
    record.attempts += 1
    record.updated_at = now

    if not hmac.compare_digest(record.token_hash, hash_token(token)):
        session.add(record)
        session.flush()
        return VerificationResult(False, PENDING, "invalid token")

    record.status = VERIFIED
    record.verified_at = now
    session.add(record)
    session.flush()
    return VerificationResult(True, VERIFIED, "verified")


def mark_bounced(
    session: Session,
    *,
    user_id: int,
    environment: str,
    email: str,
    now: datetime,
) -> int:
    """Mark every record for this email address BOUNCED. Returns count updated."""
    target = hash_email(email)
    records = session.exec(
        select(EmailVerification).where(
            EmailVerification.user_id == user_id,
            EmailVerification.environment == environment,
            EmailVerification.email_hash == target,
        )
    ).all()
    updated = 0
    for record in records:
        if record.status == BOUNCED:
            continue
        record.status = BOUNCED
        record.updated_at = now
        session.add(record)
        updated += 1
    session.flush()
    return updated


def revoke(
    session: Session,
    *,
    user_id: int,
    environment: str,
    now: datetime,
    email: str | None = None,
) -> int:
    """Revoke a user's verification(s); optionally scoped to one email hash."""
    stmt = select(EmailVerification).where(
        EmailVerification.user_id == user_id,
        EmailVerification.environment == environment,
    )
    if email is not None:
        stmt = stmt.where(EmailVerification.email_hash == hash_email(email))
    records = session.exec(stmt).all()
    updated = 0
    for record in records:
        if record.status in (REVOKED, BOUNCED):
            continue
        record.status = REVOKED
        record.updated_at = now
        session.add(record)
        updated += 1
    session.flush()
    return updated


def is_email_ready(
    session: Session,
    user_id: int,
    environment: str,
    now: datetime,
) -> bool:
    """True only if a current VERIFIED email exists with no unresolved bounce.

    A bounce on a *different* (older) email address does not block a freshly
    verified one, so readiness is evaluated per email hash.
    """
    records = session.exec(
        select(EmailVerification).where(
            EmailVerification.user_id == user_id,
            EmailVerification.environment == environment,
        )
    ).all()
    verified = {r.email_hash for r in records if r.status == VERIFIED}
    bounced = {r.email_hash for r in records if r.status == BOUNCED}
    return bool(verified - bounced)
