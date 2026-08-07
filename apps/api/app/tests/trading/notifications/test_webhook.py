"""Inbound webhook verification: signature, freshness, replay, allowlist."""
from __future__ import annotations

import hmac
from datetime import datetime, timezone
from hashlib import sha256

import pytest

from app.trading.notifications.providers.fixtures import FakeEmailProvider  # noqa: F401
from app.trading.notifications.webhook import (
    VerifiedWebhookEvent,
    WebhookVerificationError,
    verify_webhook,
)

SECRET = "whsec_test"
NOW = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)
NOW_EPOCH = int(NOW.timestamp())
BODY = b'{"event":"delivered"}'
ALLOWED = frozenset({"email.delivered", "email.bounced"})


def _sign(timestamp: int, body: bytes = BODY, secret: str = SECRET) -> str:
    signing_input = f"{timestamp}.".encode("utf-8") + body
    return hmac.new(secret.encode("utf-8"), signing_input, sha256).hexdigest()


def _verify(**overrides):
    kwargs = dict(
        secret=SECRET,
        signature=_sign(NOW_EPOCH),
        timestamp=NOW_EPOCH,
        body=BODY,
        now=NOW,
        seen_ids=set(),
        event_id="evt-1",
        allowed_event_types=ALLOWED,
        event_type="email.delivered",
        max_skew_seconds=300,
    )
    kwargs.update(overrides)
    return verify_webhook(**kwargs)


def test_valid_webhook_returns_normalized_event():
    event = _verify()
    assert isinstance(event, VerifiedWebhookEvent)
    assert event.event_id == "evt-1"
    assert event.event_type == "email.delivered"
    assert event.body == BODY


def test_bad_signature_rejected():
    with pytest.raises(WebhookVerificationError):
        _verify(signature="deadbeef")


def test_tampered_body_rejected():
    # Signature computed over the original body; a changed body must fail.
    with pytest.raises(WebhookVerificationError):
        _verify(body=b'{"event":"bounced"}')


def test_stale_timestamp_rejected():
    old = NOW_EPOCH - 600
    with pytest.raises(WebhookVerificationError):
        _verify(timestamp=old, signature=_sign(old))


def test_future_timestamp_rejected():
    future = NOW_EPOCH + 600
    with pytest.raises(WebhookVerificationError):
        _verify(timestamp=future, signature=_sign(future))


def test_replayed_event_id_rejected():
    seen: set[str] = set()
    _verify(seen_ids=seen)  # first time records evt-1
    assert "evt-1" in seen
    with pytest.raises(WebhookVerificationError):
        _verify(seen_ids=seen)  # replay


def test_disallowed_event_type_rejected():
    with pytest.raises(WebhookVerificationError):
        _verify(event_type="email.spam_report")


def test_missing_fields_rejected():
    with pytest.raises(WebhookVerificationError):
        _verify(signature="")
    with pytest.raises(WebhookVerificationError):
        _verify(event_id="")
    with pytest.raises(WebhookVerificationError):
        _verify(secret="")


def test_first_verify_records_seen_id_only_after_full_success():
    # A request that fails the allowlist must not consume/record the event id.
    seen: set[str] = set()
    with pytest.raises(WebhookVerificationError):
        _verify(seen_ids=seen, event_type="nope")
    assert "evt-1" not in seen
