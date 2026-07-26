"""Append-only audit helpers for V1 and compatibility mutations."""
from __future__ import annotations

from typing import Any

from sqlmodel import Session

from ..models import AuditEvent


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
    """Stage one immutable audit fact in the caller's transaction."""
    event = AuditEvent(
        actor_address=actor_id if actor_type == "user" else "",
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        before=before or {},
        after=after or {},
        request_id=request_id,
        ip_address=ip_address,
        user_agent=user_agent,
        outcome=outcome,
        metadata_json=metadata_json,
    )
    session.add(event)
    return event
