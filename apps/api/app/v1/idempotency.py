"""Database-backed idempotency claims shared by wallet and runtime mutations."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .errors import ErrorCode, V1Error
from .models import IdempotencyRecord, utcnow
from .redaction import redact_bounded_details


@dataclass(frozen=True)
class IdempotencyClaim:
    record: IdempotencyRecord


def canonical_request_hash(payload: object) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_claim(
    session: Session,
    principal_type: str,
    principal_id: str,
    endpoint: str,
    key: str,
) -> IdempotencyRecord | None:
    return session.exec(
        select(IdempotencyRecord).where(
            IdempotencyRecord.principal_type == principal_type,
            IdempotencyRecord.principal_id == principal_id,
            IdempotencyRecord.endpoint == endpoint,
            IdempotencyRecord.idempotency_key == key,
        )
    ).first()


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _ensure_sqlite_outer_transaction(session: Session) -> None:
    """Keep releasing a first savepoint from committing the caller's claim.

    Python's sqlite3 legacy transaction mode does not BEGIN for SELECT and a
    SAVEPOINT may therefore become the outermost transaction. Releasing that
    savepoint commits it, making a later caller rollback ineffective. Start the
    real outer transaction explicitly; PostgreSQL already has this behavior.
    """
    connection = session.connection()
    if connection.dialect.name != "sqlite":
        return
    proxied = connection.connection
    driver = getattr(proxied, "driver_connection", proxied)
    if not getattr(driver, "in_transaction", False):
        connection.exec_driver_sql("BEGIN")


def claim_idempotency(
    session: Session,
    principal_type: str,
    principal_id: str,
    endpoint: str,
    key: str,
    payload: object,
    *,
    use_savepoint: bool = True,
) -> IdempotencyClaim:
    """Insert a processing claim or raise typed replay/conflict errors."""
    request_hash = canonical_request_hash(payload)
    existing = load_claim(session, principal_type, principal_id, endpoint, key)
    if existing is not None and _as_utc(existing.expires_at) <= utcnow():
        session.delete(existing)
        session.flush()
        existing = None
    if existing is not None:
        if existing.request_hash != request_hash:
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotency key was used with another payload",
            )
        if existing.status == "completed":
            raise V1Error(
                409,
                ErrorCode.IDEMPOTENCY_REPLAY,
                "Operation already completed",
                {
                    "response_status": existing.response_status,
                    "resource_type": existing.resource_type,
                    "resource_id": existing.resource_id,
                },
            )
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Operation with this key is in progress",
        )

    record = IdempotencyRecord(
        principal_type=principal_type,
        principal_id=principal_id,
        endpoint=endpoint,
        idempotency_key=key,
        request_hash=request_hash,
        expires_at=utcnow() + timedelta(hours=24),
    )
    if use_savepoint:
        _ensure_sqlite_outer_transaction(session)
        try:
            with session.begin_nested():
                session.add(record)
                session.flush()
        except IntegrityError:
            session.expire_all()
            return claim_idempotency(
                session,
                principal_type,
                principal_id,
                endpoint,
                key,
                payload,
                use_savepoint=use_savepoint,
            )
    else:
        try:
            session.add(record)
            session.flush()
        except IntegrityError:
            session.rollback()
            return claim_idempotency(
                session,
                principal_type,
                principal_id,
                endpoint,
                key,
                payload,
                use_savepoint=use_savepoint,
            )
    return IdempotencyClaim(record)


def complete_idempotency(
    session: Session,
    claim: IdempotencyClaim,
    response_status: int,
    resource_type: str,
    resource_id: str,
    response_body: dict,
) -> None:
    claim.record.status = "completed"
    claim.record.response_status = response_status
    claim.record.resource_type = resource_type
    claim.record.resource_id = resource_id
    claim.record.response_body = redact_bounded_details(response_body)
    claim.record.completed_at = utcnow()
    session.add(claim.record)
