"""Email verification: hashing, expiry, replay, rate-limit, bounce/revoke."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.trading.models.notifications import EmailVerification
from app.trading.notifications import email_verification as ev

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
ENV = "testnet"
EMAIL = "Owner@Example.com"


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _issue(session, *, token="tok-123", email=EMAIL, ttl_minutes=30, user_id=1):
    return ev.issue_verification(
        session,
        user_id=user_id,
        environment=ENV,
        email=email,
        token=token,
        expires_at=NOW + timedelta(minutes=ttl_minutes),
        now=NOW,
    )


def test_token_is_stored_only_as_a_hash(session):
    record = _issue(session, token="super-secret-token")
    assert record.token_hash == ev.hash_token("super-secret-token")
    assert record.token_hash != "super-secret-token"
    # The plaintext token never appears anywhere on the row.
    row = session.exec(select(EmailVerification)).one()
    assert "super-secret-token" not in (row.token_hash + row.email_hash)


def test_email_is_stored_only_as_a_normalized_hash(session):
    record = _issue(session, email="Owner@Example.com")
    assert record.email_hash == ev.hash_email("owner@example.com")
    assert "@" not in record.email_hash


def test_verify_success_marks_verified(session):
    _issue(session, token="good")
    result = ev.verify(session, user_id=1, environment=ENV, token="good", now=NOW)
    assert result.ok is True
    row = session.exec(select(EmailVerification)).one()
    assert row.status == ev.VERIFIED
    # SQLite reads datetimes back tz-naive; compare the wall-clock instant.
    assert row.verified_at.replace(tzinfo=None) == NOW.replace(tzinfo=None)


def test_expired_token_rejected(session):
    _issue(session, token="good", ttl_minutes=10)
    later = NOW + timedelta(minutes=11)
    result = ev.verify(session, user_id=1, environment=ENV, token="good", now=later)
    assert result.ok is False
    assert result.status == ev.EXPIRED


def test_replay_rejected_single_use(session):
    _issue(session, token="good")
    first = ev.verify(session, user_id=1, environment=ENV, token="good", now=NOW)
    assert first.ok is True
    # A second verification of the same token must never succeed again.
    second = ev.verify(session, user_id=1, environment=ENV, token="good", now=NOW)
    assert second.ok is False


def test_rate_limit_locks_out_after_cap(session):
    _issue(session, token="good")
    # Three wrong guesses exhaust the cap of 3.
    for _ in range(3):
        r = ev.verify(
            session, user_id=1, environment=ENV, token="wrong", now=NOW, max_attempts=3
        )
        assert r.ok is False
    # Even the correct token is now rejected — the record is rate-limited.
    blocked = ev.verify(
        session, user_id=1, environment=ENV, token="good", now=NOW, max_attempts=3
    )
    assert blocked.ok is False
    assert "rate limit" in blocked.reason


def test_wrong_token_rejected_and_counts_attempt(session):
    record = _issue(session, token="good")
    r = ev.verify(session, user_id=1, environment=ENV, token="bad", now=NOW)
    assert r.ok is False
    session.refresh(record)
    assert record.attempts == 1
    assert record.status == ev.PENDING


def test_bounced_email_blocks_and_is_not_ready(session):
    _issue(session, token="good")
    ev.verify(session, user_id=1, environment=ENV, token="good", now=NOW)
    assert ev.is_email_ready(session, 1, ENV, NOW) is True
    ev.mark_bounced(session, user_id=1, environment=ENV, email=EMAIL, now=NOW)
    assert ev.is_email_ready(session, 1, ENV, NOW) is False


def test_revoked_email_cannot_verify(session):
    _issue(session, token="good")
    ev.revoke(session, user_id=1, environment=ENV, now=NOW)
    result = ev.verify(session, user_id=1, environment=ENV, token="good", now=NOW)
    assert result.ok is False
    assert ev.is_email_ready(session, 1, ENV, NOW) is False


def test_not_ready_before_verification(session):
    _issue(session, token="good")
    assert ev.is_email_ready(session, 1, ENV, NOW) is False


def test_reverify_new_email_after_bounce_is_ready(session):
    # Old email verified then bounced.
    _issue(session, token="old-tok", email="old@example.com")
    ev.verify(session, user_id=1, environment=ENV, token="old-tok", now=NOW)
    ev.mark_bounced(session, user_id=1, environment=ENV, email="old@example.com", now=NOW)
    assert ev.is_email_ready(session, 1, ENV, NOW) is False
    # A fresh, different email is verified — readiness returns.
    _issue(session, token="new-tok", email="new@example.com")
    ev.verify(session, user_id=1, environment=ENV, token="new-tok", now=NOW)
    assert ev.is_email_ready(session, 1, ENV, NOW) is True
