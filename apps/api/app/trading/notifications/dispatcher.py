"""Incident notification dispatcher (Plan 4).

Guarantees:

* **Idempotent by material key.** One :class:`NotificationEvent` per
  ``incident_id | event_type | material_state_version | channel``. A repeated
  dispatch for the same key never creates a second event and never re-sends —
  it is one notification per material state, not one per retry.
* **Append-only, sanitized attempts.** Every send is recorded as a
  :class:`NotificationDeliveryAttempt` whose ``attempt_no`` increments and whose
  error is a short, PII-free reason code — never the raw provider payload.
* **Never breaks the emergency path.** A provider/sender failure is caught,
  recorded as FAILED or RETRYABLE, and swallowed. :func:`dispatch` never raises
  out of the notification path, so it can be called from emergency handling
  without risk of blocking it.

The sender is an injected :class:`NotificationSenderPort`; production wiring uses
the fail-closed default in :mod:`.providers.ports`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from sqlmodel import Session, func, select

from app.trading.models.notifications import (
    NotificationDeliveryAttempt,
    NotificationEvent,
)

from .providers.ports import NotificationSenderPort, SendError

# Supported material event types. Membership is not enforced by dispatch (the
# emergency path must never reject on an unknown type), but these are the
# canonical values used across the live-trading incident lifecycle.
EVENT_INCIDENT_OPENED = "incident_opened"
EVENT_MATERIAL_STATE_UPDATE = "material_state_update"
EVENT_EMERGENCY_EXIT_INCOMPLETE = "emergency_exit_incomplete"
EVENT_REMAINING_EXPOSURE_CHANGED = "remaining_exposure_changed"
EVENT_SIGNER_VENUE_RECOVERY = "signer_venue_recovery"
EVENT_CREDENTIAL_REVOCATION_STATUS = "credential_revocation_status"
EVENT_RECOVERY_AVAILABLE = "recovery_available"
EVENT_INCIDENT_RESOLVED = "incident_resolved"

SUPPORTED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        EVENT_INCIDENT_OPENED,
        EVENT_MATERIAL_STATE_UPDATE,
        EVENT_EMERGENCY_EXIT_INCOMPLETE,
        EVENT_REMAINING_EXPOSURE_CHANGED,
        EVENT_SIGNER_VENUE_RECOVERY,
        EVENT_CREDENTIAL_REVOCATION_STATUS,
        EVENT_RECOVERY_AVAILABLE,
        EVENT_INCIDENT_RESOLVED,
    }
)

# Delivery outcomes / final statuses.
SENT = "SENT"
FAILED = "FAILED"
RETRYABLE = "RETRYABLE"
PENDING = "PENDING"


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Outcome of a dispatch call.

    ``deduped`` is True when an event for the material key already existed, in
    which case nothing was sent and ``attempt`` is None.
    """

    event: NotificationEvent
    outcome: str
    deduped: bool
    attempt: Optional[NotificationDeliveryAttempt] = None


def build_dedup_key(
    *, incident_id: str, event_type: str, material_state_version: int, channel: str
) -> str:
    return f"{incident_id}|{event_type}|{material_state_version}|{channel}"


def _sanitize_error(exc: BaseException) -> tuple[str, bool]:
    """Return a (PII-free reason code, retryable) pair for a failed send.

    A :class:`SendError` carries its own sanitized code and retryable flag. Any
    other exception is reduced to its *type name only* — the message is dropped
    because it may embed a payload, address, or other PII.
    """
    if isinstance(exc, SendError):
        return exc.sanitized, exc.retryable
    # Type name only — the message may embed a payload/address/PII.
    return f"unexpected_error:{type(exc).__name__}", False


def dispatch(
    session: Session,
    *,
    incident_id: str,
    event_type: str,
    material_state_version: int,
    channel: str,
    user_id: Optional[int],
    now: datetime,
    sender: NotificationSenderPort,
    environment: str,
) -> DispatchResult:
    """Dispatch one notification for a material key, idempotently and safely."""
    dedup_key = build_dedup_key(
        incident_id=incident_id,
        event_type=event_type,
        material_state_version=material_state_version,
        channel=channel,
    )

    existing = session.exec(
        select(NotificationEvent).where(NotificationEvent.dedup_key == dedup_key)
    ).first()
    if existing is not None:
        # Idempotent: the material key was already handled. Do not re-send and do
        # not record another attempt — one notification per material state.
        return DispatchResult(event=existing, outcome=existing.final_status, deduped=True)

    event = NotificationEvent(
        environment=environment,
        dedup_key=dedup_key,
        incident_id=incident_id,
        event_type=event_type,
        material_state_version=material_state_version,
        channel=channel,
        user_id=user_id,
        final_status=PENDING,
        created_at=now,
        updated_at=now,
    )
    session.add(event)
    session.flush()  # assign event.id

    next_attempt_no = (
        session.exec(
            select(func.coalesce(func.max(NotificationDeliveryAttempt.attempt_no), 0)).where(
                NotificationDeliveryAttempt.notification_event_id == event.id
            )
        ).one()
        + 1
    )

    outcome = SENT
    provider: Optional[str] = None
    provider_reference: Optional[str] = None
    sanitized_error: Optional[str] = None

    # The emergency path must never be broken by a notification failure: any
    # exception the sender raises is caught, sanitized, and recorded — never
    # propagated.
    try:
        receipt = sender.send(
            channel=channel,
            event_type=event_type,
            incident_id=incident_id,
            material_state_version=material_state_version,
            user_id=user_id,
        )
        provider = receipt.provider
        provider_reference = receipt.provider_reference
    except Exception as exc:  # noqa: BLE001 — fail-safe: nothing may escape
        sanitized_error, retryable = _sanitize_error(exc)
        outcome = RETRYABLE if retryable else FAILED

    attempt = NotificationDeliveryAttempt(
        environment=environment,
        notification_event_id=event.id,
        attempt_no=next_attempt_no,
        outcome=outcome,
        provider=provider,
        provider_reference=provider_reference,
        sanitized_error=sanitized_error,
        created_at=now,
    )
    session.add(attempt)

    event.final_status = outcome
    event.updated_at = now
    session.add(event)
    session.flush()

    return DispatchResult(event=event, outcome=outcome, deduped=False, attempt=attempt)
