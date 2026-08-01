"""HTTP idempotency for ``/v1/live`` commands (Plan 5, Decision P2).

Wraps the existing ``app.v1.idempotency`` engine (backed by
``idempotency_records``) with a Plan-5 scope that binds the authenticated user,
the operation/route, the agent (where applicable), the environment, the
``Idempotency-Key``, and the canonical request hash. The stored record also
carries the **domain idempotency key** and the **operation reference** so the
HTTP layer never mints a new domain key on replay. Replaying the same key with
the same content returns the stored response; reusing the key with different
content is a typed ``IDEMPOTENCY_CONFLICT``.

State-changing routes call :func:`run_idempotent` from their first
implementation, so the HTTP record and the domain-level protection are always
both in force.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from sqlmodel import Session

from app.v1.errors import V1Error
from app.v1.idempotency import (
    canonical_request_hash,
    claim_idempotency,
    complete_idempotency,
    load_claim,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode

_PRINCIPAL_TYPE = "live_user"


def build_scope(
    *, operation: str, agent_id: Optional[int], environment: Optional[str]
) -> str:
    """Compose the route/operation/agent/environment scope for the record."""
    parts = [f"live:{operation}"]
    if agent_id is not None:
        parts.append(f"agent={agent_id}")
    if environment is not None:
        parts.append(f"env={environment}")
    return ":".join(parts)


@dataclass(frozen=True, slots=True)
class CommandResult:
    """The result of a command body: an HTTP status, the response body, and the
    authoritative domain references to persist on the idempotency record."""

    status: int
    body: dict
    domain_key: str
    operation_reference: str
    resource_type: str = "live"


def run_idempotent(
    session: Session,
    *,
    user_id: int,
    operation: str,
    key: str,
    payload: object,
    execute: Callable[[], CommandResult],
    agent_id: Optional[int] = None,
    environment: Optional[str] = None,
) -> tuple[int, dict]:
    """Run ``execute`` at most once per (user, operation, agent, env, key).

    - Same key + same content, already completed → return the stored response
      (replay); ``execute`` is not run and no new domain key is minted.
    - Same key + different content → ``IDEMPOTENCY_CONFLICT``.
    - Otherwise claim, run ``execute``, persist the response + domain key +
      operation reference, and return.
    """
    scope = build_scope(operation=operation, agent_id=agent_id, environment=environment)
    principal_id = str(user_id)
    request_hash = canonical_request_hash(payload)

    existing = load_claim(session, _PRINCIPAL_TYPE, principal_id, scope, key)
    if existing is not None:
        if existing.request_hash != request_hash:
            raise LiveApiError(LiveErrorCode.IDEMPOTENCY_CONFLICT)
        if existing.status == "completed":
            # Replay: return the stored response (without internal bookkeeping);
            # do not re-run or re-mint a domain key.
            stored = dict(existing.response_body or {})
            stored.pop("_domain_key", None)
            stored.pop("_operation_reference", None)
            return int(existing.response_status or 200), stored
        # An in-progress claim with the same content is a conflict (concurrent).
        raise LiveApiError(LiveErrorCode.IDEMPOTENCY_CONFLICT)

    try:
        claim = claim_idempotency(
            session, _PRINCIPAL_TYPE, principal_id, scope, key, payload
        )
    except V1Error as err:  # secret-shaped key, or a race lost to another claim
        raise LiveApiError(LiveErrorCode.IDEMPOTENCY_CONFLICT, str(err))

    result = execute()

    # Persist the domain key + operation reference alongside the response so a
    # future replay is answered without touching the domain layer again.
    body = dict(result.body)
    body["_domain_key"] = result.domain_key
    body["_operation_reference"] = result.operation_reference
    complete_idempotency(
        session,
        claim,
        response_status=result.status,
        resource_type=result.resource_type,
        resource_id=result.operation_reference,
        response_body=body,
    )
    session.commit()
    # Return the caller-facing body (without the internal bookkeeping keys).
    return result.status, result.body
