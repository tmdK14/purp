"""HTTP idempotency for ``/v1/live`` commands (Plan 5, Decision P2 + correction).

Persistent (``idempotency_records``) and safe across process restarts and
concurrent requests. Each record has an explicit state:

- ``IN_PROGRESS``     — claimed, handler running (a concurrent same-key request
  is a conflict; a duplicate never calls the domain service twice);
- ``COMPLETED``       — replay returns the stored response without re-running;
- ``FAILED_FINAL``    — a typed business rejection; replay re-raises the same
  typed error (never a raw exception body);
- ``FAILED_RETRYABLE``— an unexpected/transient failure; a later same-key request
  may retry.

The scope binds the authenticated user, the operation/route, the agent (where
applicable), and the environment; the canonical request hash binds the content
(deterministic JSON key ordering + Decimal/timestamp canonicalization). The
record also carries the domain idempotency key + operation reference, so a replay
never mints a new domain key and the domain service (with its own deterministic
key) is the authoritative protection against duplicated business effects.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from hashlib import sha256
from typing import Callable, Optional

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.models import IdempotencyRecord

_PRINCIPAL_TYPE = "live_user"
_TTL_SECONDS = 24 * 3600


class IdemState(StrEnum):
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED_RETRYABLE = "FAILED_RETRYABLE"
    FAILED_FINAL = "FAILED_FINAL"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def build_scope(
    *, operation: str, agent_id: Optional[int], environment: Optional[str]
) -> str:
    parts = [f"live:{operation}"]
    if agent_id is not None:
        parts.append(f"agent={agent_id}")
    if environment is not None:
        parts.append(f"env={environment}")
    return ":".join(parts)


def canonical_hash(payload: object) -> str:
    """Deterministic content hash: sorted keys, Decimals/timestamps as strings."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class CommandResult:
    status: int
    body: dict
    domain_key: str
    operation_reference: str
    resource_type: str = "live"


def _load(session: Session, scope: str, principal_id: str, key: str) -> Optional[IdempotencyRecord]:
    return session.exec(
        select(IdempotencyRecord).where(
            IdempotencyRecord.principal_type == _PRINCIPAL_TYPE,
            IdempotencyRecord.principal_id == principal_id,
            IdempotencyRecord.endpoint == scope,
            IdempotencyRecord.idempotency_key == key,
        )
    ).first()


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
    scope = build_scope(operation=operation, agent_id=agent_id, environment=environment)
    principal_id = str(user_id)
    request_hash = canonical_hash(payload)

    existing = _load(session, scope, principal_id, key)
    if existing is not None:
        expired = _aware(existing.expires_at) <= _now()
        if existing.request_hash != request_hash:
            raise LiveApiError(LiveErrorCode.IDEMPOTENCY_CONFLICT)
        if existing.status == IdemState.COMPLETED:
            body = dict(existing.response_body or {})
            body.pop("_domain_key", None)
            body.pop("_operation_reference", None)
            return int(existing.response_status or 200), body
        if existing.status == IdemState.FAILED_FINAL:
            # Re-raise the same typed rejection (safe code only; never a raw body).
            code = (existing.response_body or {}).get("code", LiveErrorCode.VALIDATION_ERROR)
            raise LiveApiError(LiveErrorCode(code))
        if existing.status == IdemState.IN_PROGRESS and not expired:
            # A concurrent request with the same content is a conflict; the domain
            # service is never called twice.
            raise LiveApiError(LiveErrorCode.IDEMPOTENCY_CONFLICT, "operation in progress")
        # FAILED_RETRYABLE, or an expired stale IN_PROGRESS -> retry: reclaim.
        existing.status = IdemState.IN_PROGRESS
        existing.expires_at = _now() + _ttl()
        session.add(existing)
        session.commit()
        record = existing
    else:
        record = IdempotencyRecord(
            principal_type=_PRINCIPAL_TYPE, principal_id=principal_id, endpoint=scope,
            idempotency_key=key, request_hash=request_hash, status=IdemState.IN_PROGRESS,
            expires_at=_now() + _ttl(),
        )
        session.add(record)
        try:
            session.commit()
        except IntegrityError:
            # Lost the race to a concurrent identical request: reload and branch.
            session.rollback()
            other = _load(session, scope, principal_id, key)
            if other is not None and other.status == IdemState.COMPLETED and other.request_hash == request_hash:
                body = dict(other.response_body or {})
                body.pop("_domain_key", None)
                body.pop("_operation_reference", None)
                return int(other.response_status or 200), body
            raise LiveApiError(LiveErrorCode.IDEMPOTENCY_CONFLICT, "operation in progress")

    # --- run the handler at most once --------------------------------------- #
    try:
        result = execute()
    except LiveApiError as err:
        # A typed business rejection: record FAILED_FINAL with the safe code only.
        record.status = IdemState.FAILED_FINAL
        record.response_status = err.status_code
        record.response_body = {"code": err.code.value}
        record.completed_at = _now()
        session.add(record)
        session.commit()
        raise
    except Exception:
        # Unexpected/transient: FAILED_RETRYABLE; never cache a raw exception body.
        record.status = IdemState.FAILED_RETRYABLE
        record.response_body = {}
        session.add(record)
        session.commit()
        raise

    body = dict(result.body)
    body["_domain_key"] = result.domain_key
    body["_operation_reference"] = result.operation_reference
    record.status = IdemState.COMPLETED
    record.response_status = result.status
    record.resource_type = result.resource_type
    record.resource_id = result.operation_reference
    record.response_body = body
    record.completed_at = _now()
    session.add(record)
    session.commit()
    return result.status, result.body


def _ttl():
    from datetime import timedelta

    return timedelta(seconds=_TTL_SECONDS)
