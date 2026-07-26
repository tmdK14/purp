"""Database-backed idempotency claims shared by wallet and runtime mutations."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import NoReturn

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .errors import ErrorCode, V1Error
from .models import IdempotencyRecord, utcnow
from .redaction import contains_secret, redact_bounded_details


@dataclass(frozen=True)
class IdempotencyClaim:
    record: IdempotencyRecord


_IDEMPOTENCY_CONSTRAINT = "uq_idempotency_principal_endpoint_key"
_IDEMPOTENCY_SQLITE_COLUMNS = (
    "idempotency_records.principal_type",
    "idempotency_records.principal_id",
    "idempotency_records.endpoint",
    "idempotency_records.idempotency_key",
)


def is_expected_unique_violation(
    error: IntegrityError,
    *,
    constraint: str,
    sqlite_columns: tuple[str, ...],
) -> bool:
    """Classify one named PostgreSQL or exact SQLite unique collision."""
    original = error.orig
    diagnostic = getattr(original, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)
    if constraint_name is not None:
        sqlstate = getattr(original, "sqlstate", None) or getattr(
            original, "pgcode", None
        )
        return constraint_name == constraint and sqlstate == "23505"

    message = str(original).strip()
    prefix = "unique constraint failed:"
    if not message.lower().startswith(prefix):
        return False
    actual_columns = tuple(
        column.strip().lower()
        for column in message[len(prefix) :].split(",")
    )
    return actual_columns == tuple(column.lower() for column in sqlite_columns)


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


def _raise_existing_claim(
    existing: IdempotencyRecord, request_hash: str
) -> NoReturn:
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


def _raise_collision_winner(
    session: Session,
    error: IntegrityError,
    principal_type: str,
    principal_id: str,
    endpoint: str,
    key: str,
    request_hash: str,
    *,
    rollback: bool,
) -> NoReturn:
    if not is_expected_unique_violation(
        error,
        constraint=_IDEMPOTENCY_CONSTRAINT,
        sqlite_columns=_IDEMPOTENCY_SQLITE_COLUMNS,
    ):
        raise error
    if rollback:
        session.rollback()
    else:
        session.expire_all()
    winner = load_claim(session, principal_type, principal_id, endpoint, key)
    if winner is None:
        raise error
    _raise_existing_claim(winner, request_hash)


def preclassify_idempotency(
    session: Session,
    principal_type: str,
    principal_id: str,
    endpoint: str,
    key: str,
    payload: object,
) -> None:
    """Classify a live existing claim without creating a new processing row."""
    if contains_secret(key):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Idempotency key contains secret-shaped data",
        )
    existing = load_claim(session, principal_type, principal_id, endpoint, key)
    if existing is None or _as_utc(existing.expires_at) <= utcnow():
        return
    _raise_existing_claim(existing, canonical_request_hash(payload))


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
    if contains_secret(key):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Idempotency key contains secret-shaped data",
        )
    request_hash = canonical_request_hash(payload)
    existing = load_claim(session, principal_type, principal_id, endpoint, key)
    if existing is not None and _as_utc(existing.expires_at) <= utcnow():
        session.delete(existing)
        session.flush()
        existing = None
    if existing is not None:
        _raise_existing_claim(existing, request_hash)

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
        except IntegrityError as error:
            _raise_collision_winner(
                session,
                error,
                principal_type,
                principal_id,
                endpoint,
                key,
                request_hash,
                rollback=False,
            )
    else:
        try:
            session.add(record)
            session.flush()
        except IntegrityError as error:
            _raise_collision_winner(
                session,
                error,
                principal_type,
                principal_id,
                endpoint,
                key,
                request_hash,
                rollback=True,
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
