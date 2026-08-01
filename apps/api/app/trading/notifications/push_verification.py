"""Push-subscription verification (Plan 4).

A device is only "ready" once its push subscription has passed a live delivery
test. A user may register multiple devices; revoking one never affects the
others, and a device can be replaced (old revoked, new registered) atomically.
Readiness requires **at least one** currently-TESTED, non-revoked subscription.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlmodel import Session, select

from app.trading.models.notifications import PushSubscription

# Status constants (mirror the model CHECK constraint).
PENDING = "PENDING"
TESTED = "TESTED"
REVOKED = "REVOKED"
EXPIRED = "EXPIRED"


@dataclass(frozen=True, slots=True)
class ReplaceResult:
    """Result of replacing a device: the revoked old row (if any) + the new row."""

    revoked: PushSubscription | None
    registered: PushSubscription


def _find(
    session: Session, *, environment: str, provider: str, endpoint_ref: str,
    user_id: int | None = None,
) -> PushSubscription | None:
    stmt = select(PushSubscription).where(
        PushSubscription.environment == environment,
        PushSubscription.provider == provider,
        PushSubscription.endpoint_ref == endpoint_ref,
    )
    if user_id is not None:
        # Scope to the caller so a user can never test/revoke another user's device.
        stmt = stmt.where(PushSubscription.user_id == user_id)
    return session.exec(stmt).first()


def register_subscription(
    session: Session,
    *,
    user_id: int,
    environment: str,
    provider: str,
    endpoint_ref: str,
    now: datetime,
) -> PushSubscription:
    """Register a new PENDING push subscription for a device endpoint."""
    record = PushSubscription(
        environment=environment,
        user_id=user_id,
        provider=provider,
        endpoint_ref=endpoint_ref,
        status=PENDING,
        created_at=now,
        updated_at=now,
    )
    session.add(record)
    session.flush()
    return record


def record_successful_test(
    session: Session,
    *,
    environment: str,
    provider: str,
    endpoint_ref: str,
    now: datetime,
    user_id: int | None = None,
) -> PushSubscription:
    """Mark a subscription TESTED after a real delivery test succeeded.

    When ``user_id`` is provided the lookup is scoped to that user, so one user
    can never mark another user's device TESTED (cross-tenant readiness forgery).
    """
    record = _find(
        session, environment=environment, provider=provider, endpoint_ref=endpoint_ref,
        user_id=user_id,
    )
    if record is None:
        raise LookupError("push subscription not found")
    if record.status == REVOKED:
        raise ValueError("cannot test a revoked subscription")
    record.status = TESTED
    record.last_tested_at = now
    record.updated_at = now
    session.add(record)
    session.flush()
    return record


def revoke(
    session: Session,
    *,
    environment: str,
    provider: str,
    endpoint_ref: str,
    now: datetime,
    user_id: int | None = None,
) -> PushSubscription:
    """Revoke a single device subscription (idempotent). Scoped to ``user_id``
    when provided so a user cannot revoke another user's device."""
    record = _find(
        session, environment=environment, provider=provider, endpoint_ref=endpoint_ref,
        user_id=user_id,
    )
    if record is None:
        raise LookupError("push subscription not found")
    if record.status != REVOKED:
        record.status = REVOKED
        record.revoked_at = now
        record.updated_at = now
        session.add(record)
        session.flush()
    return record


def replace_device(
    session: Session,
    *,
    user_id: int,
    environment: str,
    provider: str,
    old_endpoint_ref: str,
    new_endpoint_ref: str,
    now: datetime,
) -> ReplaceResult:
    """Revoke the old device endpoint (if present) and register a new PENDING one."""
    revoked: PushSubscription | None = None
    existing = _find(
        session, environment=environment, provider=provider, endpoint_ref=old_endpoint_ref
    )
    if existing is not None:
        revoked = revoke(
            session,
            environment=environment,
            provider=provider,
            endpoint_ref=old_endpoint_ref,
            now=now,
        )
    registered = register_subscription(
        session,
        user_id=user_id,
        environment=environment,
        provider=provider,
        endpoint_ref=new_endpoint_ref,
        now=now,
    )
    return ReplaceResult(revoked=revoked, registered=registered)


def is_push_ready(
    session: Session,
    user_id: int,
    environment: str,
    now: datetime,
) -> bool:
    """True only if at least one current TESTED, non-revoked subscription exists."""
    record = session.exec(
        select(PushSubscription).where(
            PushSubscription.user_id == user_id,
            PushSubscription.environment == environment,
            PushSubscription.status == TESTED,
        )
    ).first()
    return record is not None
