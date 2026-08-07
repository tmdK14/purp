"""Incident dispatcher: dedup idempotency + fail-safe emergency path."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.trading.models.notifications import (
    NotificationDeliveryAttempt,
    NotificationEvent,
)
from app.trading.notifications import dispatcher as dsp
from app.trading.notifications.providers.fixtures import RecordingSender

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
ENV = "testnet"


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _dispatch(session, sender, *, version=1, event_type=dsp.EVENT_INCIDENT_OPENED):
    return dsp.dispatch(
        session,
        incident_id="inc-1",
        event_type=event_type,
        material_state_version=version,
        channel="email",
        user_id=7,
        now=NOW,
        sender=sender,
        environment=ENV,
    )


def test_dispatch_sends_and_records_sent_attempt(session):
    sender = RecordingSender()
    result = _dispatch(session, sender)
    assert result.deduped is False
    assert result.outcome == dsp.SENT
    assert len(sender.sent) == 1
    events = session.exec(select(NotificationEvent)).all()
    assert len(events) == 1
    assert events[0].final_status == dsp.SENT
    attempts = session.exec(select(NotificationDeliveryAttempt)).all()
    assert len(attempts) == 1
    assert attempts[0].attempt_no == 1


def test_dedup_no_duplicate_event_and_no_resend(session):
    sender = RecordingSender()
    first = _dispatch(session, sender)
    second = _dispatch(session, sender)  # same material key
    assert second.deduped is True
    assert second.event.id == first.event.id
    # No second event, no second send, no per-retry attempt.
    assert len(session.exec(select(NotificationEvent)).all()) == 1
    assert len(session.exec(select(NotificationDeliveryAttempt)).all()) == 1
    assert len(sender.sent) == 1


def test_new_material_version_is_a_new_notification(session):
    sender = RecordingSender()
    _dispatch(session, sender, version=1)
    r2 = _dispatch(session, sender, version=2)
    assert r2.deduped is False
    assert len(session.exec(select(NotificationEvent)).all()) == 2
    assert len(sender.sent) == 2


def test_sender_failure_is_swallowed_and_recorded(session):
    sender = RecordingSender(fail_with="smtp_unavailable", retryable=True)
    # Must not raise out of the emergency path.
    result = _dispatch(session, sender)
    assert result.deduped is False
    assert result.outcome == dsp.RETRYABLE
    attempt = session.exec(select(NotificationDeliveryAttempt)).one()
    assert attempt.outcome == dsp.RETRYABLE
    assert attempt.sanitized_error == "smtp_unavailable"
    # The event still exists with a FAILED/RETRYABLE final status.
    event = session.exec(select(NotificationEvent)).one()
    assert event.final_status == dsp.RETRYABLE


def test_unexpected_sender_exception_is_sanitized_not_leaked(session):
    class Boom:
        def send(self, **kwargs):
            raise RuntimeError("secret-user-email@example.com in message")

    result = _dispatch(session, Boom())
    assert result.outcome == dsp.FAILED
    attempt = session.exec(select(NotificationDeliveryAttempt)).one()
    # The raw message (with PII) must not be stored; only the type name.
    assert "example.com" not in (attempt.sanitized_error or "")
    assert attempt.sanitized_error == "unexpected_error:RuntimeError"


def test_permanent_failure_marked_failed(session):
    sender = RecordingSender(fail_with="hard_bounce", retryable=False)
    result = _dispatch(session, sender)
    assert result.outcome == dsp.FAILED


def test_all_supported_event_types_dispatch(session):
    sender = RecordingSender()
    for i, et in enumerate(sorted(dsp.SUPPORTED_EVENT_TYPES)):
        r = dsp.dispatch(
            session,
            incident_id="inc-multi",
            event_type=et,
            material_state_version=i,
            channel="push",
            user_id=7,
            now=NOW,
            sender=sender,
            environment=ENV,
        )
        assert r.deduped is False
    assert len(sender.sent) == len(dsp.SUPPORTED_EVENT_TYPES)
