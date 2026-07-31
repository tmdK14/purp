"""Append-only audit helpers for V1 and compatibility mutations.

Every payload is passed through :func:`~app.v1.redaction.redact_secrets`
before it is staged, so raw credentials, tokens, and other secret-shaped
values can never reach the audit log even when a caller forgets to redact
(live-trading Plan 1 Task 6). Audit rows themselves are append-only: the
``AuditEvent`` model is registered with the session-level immutability guard,
which raises on any mutation or deletion after insert.
"""
from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from ..models import AuditEvent
from .redaction import redact_secrets


def record_audit_event(
    session: Session,
    *,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str | int,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    actor_type: str = "user",
    request_id: str = "",
    ip_address: str = "",
    user_agent: str = "",
    outcome: str = "success",
    metadata_json: str = "{}",
) -> AuditEvent:
    """Stage one immutable audit fact in the caller's transaction.

    ``before``/``after``/``metadata_json`` are defensively redacted: secrets
    must never be persisted to the audit log, whatever the caller passes.
    """
    try:
        metadata = json.loads(metadata_json) if metadata_json else {}
    except (TypeError, ValueError):
        metadata = {"unparseable_metadata": True}
    event = AuditEvent(
        actor_address=actor_id if actor_type == "user" else "",
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        before=redact_secrets(before or {}),
        after=redact_secrets(after or {}),
        request_id=request_id,
        ip_address=ip_address,
        user_agent=user_agent,
        outcome=outcome,
        metadata_json=json.dumps(redact_secrets(metadata)),
    )
    session.add(event)
    return event
