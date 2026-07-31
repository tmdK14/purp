"""Plan 1 Task 6: append-only audit and idempotency guarantees.

Reuses the existing V1 services (``app.v1.audit``, ``app.v1.idempotency``)
rather than duplicating them, and proves the spec §10 requirements:

- the same idempotency key with the same payload replays the original
  resource (typed ``IDEMPOTENCY_REPLAY``), never re-executes;
- the same key with a different payload is a typed ``IDEMPOTENCY_CONFLICT``;
- audit events are append-only: mutation or deletion after insert raises;
- audit payloads never contain raw credentials or secret-shaped values,
  whatever the caller passes.
"""
from __future__ import annotations

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401  activates the immutability guard
from app.models import AuditEvent
from app.trading.models.immutability import ImmutableRecordError
from app.v1.audit import record_audit_event
from app.v1.errors import ErrorCode, V1Error
from app.v1.idempotency import claim_idempotency, complete_idempotency


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _claim(session, key="k-1", payload=None):
    return claim_idempotency(
        session, "user", "0xabc", "agent:create", key,
        payload if payload is not None else {"name": "alpha"},
        use_savepoint=False,
    )


def test_same_key_same_payload_replays_original_resource(session: Session) -> None:
    claim = _claim(session)
    complete_idempotency(
        session, claim, response_status=201,
        resource_type="agent", resource_id="42", response_body={"id": 42},
    )
    session.commit()

    with pytest.raises(V1Error) as excinfo:
        _claim(session)
    assert excinfo.value.code is ErrorCode.IDEMPOTENCY_REPLAY
    assert excinfo.value.details["resource_id"] == "42"


def test_same_key_different_payload_conflicts(session: Session) -> None:
    _claim(session, payload={"name": "alpha"})
    session.commit()

    with pytest.raises(V1Error) as excinfo:
        _claim(session, payload={"name": "beta"})
    assert excinfo.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


def test_in_progress_claim_conflicts(session: Session) -> None:
    _claim(session)
    session.commit()
    with pytest.raises(V1Error) as excinfo:
        _claim(session)
    assert excinfo.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


def test_audit_event_mutation_raises(session: Session) -> None:
    event = record_audit_event(
        session, actor_id="0xabc", action="agent.create",
        resource_type="agent", resource_id=1,
    )
    session.commit()

    event.outcome = "tampered"
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_audit_event_deletion_raises(session: Session) -> None:
    event = record_audit_event(
        session, actor_id="0xabc", action="agent.create",
        resource_type="agent", resource_id=1,
    )
    session.commit()

    session.delete(event)
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_audit_payloads_are_redacted(session: Session) -> None:
    event = record_audit_event(
        session, actor_id="0xabc", action="credential.rotate",
        resource_type="agent", resource_id=1,
        before={"api_key": "sk-live-supersecret", "note": "old"},
        after={"private_key": "0xdeadbeefcafe", "note": "new"},
        metadata_json='{"auth_token": "Bearer abc123456", "safe": "value"}',
    )
    session.commit()
    session.refresh(event)

    flattened = f"{event.before}{event.after}{event.metadata_json}"
    assert "sk-live-supersecret" not in flattened
    assert "0xdeadbeefcafe" not in flattened
    assert "abc123456" not in flattened
    assert event.before["note"] == "old"
    assert event.after["note"] == "new"


def test_audit_rows_survive_and_accumulate(session: Session) -> None:
    """Corrections are compensating records, never edits."""
    record_audit_event(
        session, actor_id="0xabc", action="mandate.approve",
        resource_type="mandate", resource_id=7, outcome="success",
    )
    record_audit_event(
        session, actor_id="0xabc", action="mandate.approve.correction",
        resource_type="mandate", resource_id=7, outcome="superseded",
    )
    session.commit()
    rows = session.exec(select(AuditEvent)).all()
    assert len(rows) == 2
