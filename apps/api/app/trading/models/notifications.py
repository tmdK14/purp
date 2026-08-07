"""Email/push verification and incident-notification persistence (Plan 4).

Hard invariants:
- Verification secrets are stored ONLY as hashes (never plaintext tokens).
- Notification events are deduplicated by
  ``incident_id + event_type + material_state_version + channel``; delivery
  attempts are append-only with sanitized errors.
- Notification failure never blocks emergency handling (enforced in the
  dispatcher, downstream of the emergency controller).
- ``environment`` CHECK-constrained to ``testnet``/``mainnet``.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, String, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow

_ENV_CHECK = "environment IN ('testnet','mainnet')"


class EmailVerification(SQLModel, table=True):
    __tablename__ = "live_email_verifications"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_email_token_hash"),
        CheckConstraint(_ENV_CHECK, name="ck_email_environment"),
        CheckConstraint(
            "status IN ('PENDING','VERIFIED','EXPIRED','BOUNCED','REVOKED')",
            name="ck_email_status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    user_id: int = Field(index=True)
    email_hash: str  # store a hash, not the raw address, for lookup/dedup
    token_hash: str  # single-use, hashed verification token
    status: str = Field(default="PENDING", index=True)  # mutable status
    expires_at: datetime
    verified_at: Optional[datetime] = Field(default=None)
    attempts: int = Field(default=0)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


class PushSubscription(SQLModel, table=True):
    __tablename__ = "live_push_subscriptions"
    __table_args__ = (
        UniqueConstraint("provider", "endpoint_ref", name="uq_push_endpoint"),
        CheckConstraint(_ENV_CHECK, name="ck_push_environment"),
        CheckConstraint(
            "status IN ('PENDING','TESTED','REVOKED','EXPIRED')",
            name="ck_push_status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    user_id: int = Field(index=True)
    provider: str
    endpoint_ref: str  # opaque provider device/subscription reference
    status: str = Field(default="PENDING", index=True)  # mutable status
    last_tested_at: Optional[datetime] = Field(default=None)
    revoked_at: Optional[datetime] = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


class NotificationEvent(SQLModel, table=True):
    """A logical notification, deduplicated by its material key."""

    __tablename__ = "live_notification_events"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_notification_dedup"),
        CheckConstraint(_ENV_CHECK, name="ck_notification_event_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    dedup_key: str  # incident_id + event_type + material_state_version + channel
    incident_id: str = Field(index=True)
    event_type: str
    material_state_version: int
    channel: str
    user_id: Optional[int] = Field(default=None, index=True)
    final_status: str = Field(default="PENDING", index=True)  # mutable status
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=utcnow, nullable=False)


class NotificationDeliveryAttempt(SQLModel, table=True):
    """Append-only delivery attempt with a sanitized error, never the payload."""

    __tablename__ = "live_notification_delivery_attempts"
    __table_args__ = (
        UniqueConstraint(
            "notification_event_id", "attempt_no", name="uq_notification_attempt",
        ),
        CheckConstraint(_ENV_CHECK, name="ck_notification_attempt_environment"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    environment: str = Field(index=True)
    notification_event_id: int = Field(index=True)
    attempt_no: int
    outcome: str  # SENT, FAILED, RETRYABLE
    provider: Optional[str] = Field(default=None)
    provider_reference: Optional[str] = Field(default=None)
    sanitized_error: Optional[str] = Field(default=None, sa_column=Column(String))
    created_at: datetime = Field(default_factory=utcnow, nullable=False)
