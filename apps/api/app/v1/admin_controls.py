"""Shared atomic admin-control execution framework (Phase 6 WS2 Task 5).

Owner-flagged gate: for every admin control, the mutation, the audit event,
and the idempotency completion must commit atomically -- all or nothing.
`execute_admin_control` is the single funnel every admin-control endpoint
must call so that gate cannot be skipped or weakened by a future control.

The 8-step sequence:

1. Authorize -- performed by the calling endpoint's dependency
   (`require_admin_principal` / `require_human_admin` / `require_machine_admin`,
   see `admin_auth.py`) *before* this function is ever called.
2. Validate `reason` (8-500 chars, no control characters) and `confirm is True`.
3. Claim idempotency (`claim_idempotency`) keyed on a canonical hash of
   `(endpoint, action, resource_id, reason, expected_state)`. A replay of the
   same key with the same canonical request returns the stored result without
   invoking `apply`; a replay with a divergent canonical request raises
   `IDEMPOTENCY_CONFLICT`.
4. Lock the target row (`target_lock(session)`, expected to use
   `with_for_update()`).
5. `apply(session, target)` performs the mutation and returns
   `(before, after, response_body)`.
6. Write the audit event in the same transaction (`record_audit_event`).
7. Complete the idempotency record with the bounded, redacted response body.
8. Commit exactly once.

Nothing in this module ever calls `session.rollback()`: an outer transaction
started by the caller (e.g. a FastAPI dependency wrapping the whole request)
must never be destroyed by this framework. If a future extension needs
partial-failure handling, use `session.begin_nested()` (a savepoint) instead
of a full rollback -- see `claim_idempotency`'s own use of this pattern.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel
from sqlmodel import Session

from .admin_auth import AdminPrincipal
from .audit import record_audit_event
from .errors import ErrorCode, V1Error
from .idempotency import canonical_request_hash, claim_idempotency, complete_idempotency, load_claim
from .redaction import redact_bounded_details, redact_secrets

_MIN_REASON_LEN = 8
_MAX_REASON_LEN = 500
_DEL = "\x7f"


class AdminControlRequest(BaseModel):
    """Base request body every admin-control endpoint extends."""

    reason: str
    confirm: bool
    expected_state: str | None = None


@dataclass(frozen=True)
class AdminControlResult:
    response_body: dict
    request_id: str
    audit_event_id: str | int | None
    replayed: bool


def validate_reason(raw: str) -> str:
    """Trim ``raw`` and enforce the 8-500 char, control-character-free rule.

    Returns the trimmed reason. Raises a 422 ``V1Error`` on any violation.
    """
    trimmed = raw.strip()
    if len(trimmed) < _MIN_REASON_LEN or len(trimmed) > _MAX_REASON_LEN:
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            f"reason must be {_MIN_REASON_LEN}-{_MAX_REASON_LEN} characters",
        )
    for character in trimmed:
        if ord(character) < 32 or character == _DEL:
            raise V1Error(
                422,
                ErrorCode.VALIDATION_ERROR,
                "reason must not contain control characters",
            )
    return trimmed


def execute_admin_control(
    session: Session,
    *,
    principal: AdminPrincipal,
    endpoint: str,
    idempotency_key: str,
    request_payload: dict,
    target_lock: Callable[[Session], Any],
    apply: Callable[[Session, Any], tuple[dict | None, dict | None, dict]],
    audit_action: str,
    resource_type: str,
    resource_id: str,
    request_id: str = "",
) -> AdminControlResult:
    """Run one admin control's mutation, audit event, and idempotency completion atomically.

    Steps 2-8 of the module docstring's sequence. Step 1 (authorization) is
    the calling endpoint's responsibility, already reflected in ``principal``.
    """
    # Step 2: validate reason + confirm.
    reason = validate_reason(str(request_payload.get("reason", "")))
    if request_payload.get("confirm") is not True:
        raise V1Error(422, ErrorCode.VALIDATION_ERROR, "confirm must be true")

    # Step 3: claim idempotency over the canonical control identity.
    canonical_payload = {
        "endpoint": endpoint,
        "action": audit_action,
        "resource_id": resource_id,
        "reason": reason,
        "expected_state": request_payload.get("expected_state"),
    }
    try:
        claim = claim_idempotency(
            session,
            principal.principal_type,
            principal.actor_id,
            endpoint,
            idempotency_key,
            canonical_payload,
        )
    except V1Error as error:
        if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
            # IDEMPOTENCY_CONFLICT (divergent canonical request, or a claim
            # still in flight) propagates untouched -- apply() is never
            # invoked.
            raise
        existing = load_claim(
            session, principal.principal_type, principal.actor_id, endpoint, idempotency_key
        )
        if existing is None:
            # The completed claim vanished between the check and the load --
            # surface the original typed error rather than guessing.
            raise
        return AdminControlResult(
            response_body=existing.response_body,
            request_id=request_id,
            audit_event_id=None,
            replayed=True,
        )

    # Step 4: lock the target row.
    target = target_lock(session)

    # Step 5: apply the mutation.
    before, after, response_body = apply(session, target)

    # Step 6: write the audit event in the same transaction. `before`/`after`
    # are redacted and bounded here -- at the framework level -- so that no
    # downstream control's `apply()` can ever land a secret in the
    # append-only, permanent AuditEvent table. `None` is passed through
    # untouched (no prior/new state to redact). If this raises (e.g. a
    # monkeypatched failure, or a real DB error), the exception propagates
    # without a commit -- the mutation above is never persisted.
    redacted_before = redact_bounded_details(before) if before is not None else None
    redacted_after = redact_bounded_details(after) if after is not None else None
    audit_event = record_audit_event(
        session,
        actor_id=principal.actor_id,
        actor_type=principal.principal_type,
        action=audit_action,
        resource_type=resource_type,
        resource_id=resource_id,
        before=redacted_before,
        after=redacted_after,
        request_id=request_id,
    )

    # Step 7: complete the idempotency record with a bounded, redacted body.
    bounded_body = redact_bounded_details(redact_secrets(response_body))
    complete_idempotency(session, claim, 200, resource_type, resource_id, bounded_body)

    # Step 8: commit exactly once.
    session.commit()

    return AdminControlResult(
        response_body=bounded_body,
        request_id=request_id,
        audit_event_id=audit_event.id,
        replayed=False,
    )
