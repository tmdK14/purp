"""Provider-agnostic inbound webhook verification (Plan 4).

Inbound provider callbacks (delivery receipts, bounces, unsubscribes) are
security-sensitive: they must be authenticated and replay-proof before any of
their content is trusted. :func:`verify_webhook` enforces, in order:

* **Strict presence** of every security-relevant field.
* **Signature** — HMAC-SHA256 over ``"{timestamp}.{body}"`` with a
  constant-time comparison.
* **Freshness** — the signed timestamp must be within ``max_skew_seconds`` of
  ``now`` (rejects stale/replayed-with-old-timestamp requests).
* **Event-type allowlisting** — only expected event types are accepted.
* **Replay prevention / idempotency** — a previously-seen ``event_id`` is
  rejected; a freshly-verified id is recorded in ``seen_ids``.

The provider's *claimed* status inside the body is never trusted for control
decisions — this function only proves authenticity and returns a normalized,
verified envelope for the caller to interpret.
"""
from __future__ import annotations

import hmac
from collections.abc import Container
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Protocol, runtime_checkable


class WebhookVerificationError(Exception):
    """Raised when an inbound webhook fails any verification check."""


@runtime_checkable
class SeenIdStore(Protocol):
    """Replay store: membership test + record. A plain ``set`` satisfies this."""

    def __contains__(self, event_id: object) -> bool: ...

    def add(self, event_id: str) -> None: ...


@dataclass(frozen=True, slots=True)
class VerifiedWebhookEvent:
    """A normalized, authenticated webhook envelope (verification succeeded)."""

    event_id: str
    event_type: str
    timestamp: int
    body: bytes


def _as_bytes(value: str | bytes) -> bytes:
    return value if isinstance(value, bytes) else value.encode("utf-8")


def verify_webhook(
    *,
    secret: str | bytes,
    signature: str,
    timestamp: int,
    body: str | bytes,
    now: datetime,
    seen_ids: SeenIdStore,
    event_id: str,
    allowed_event_types: Container[str],
    event_type: str,
    max_skew_seconds: int,
) -> VerifiedWebhookEvent:
    """Verify an inbound webhook and return its normalized event, or raise."""
    # 1) Strict presence — a missing security field is a hard failure.
    if not secret:
        raise WebhookVerificationError("missing signing secret")
    if not signature:
        raise WebhookVerificationError("missing signature")
    if timestamp is None:
        raise WebhookVerificationError("missing timestamp")
    if not event_id:
        raise WebhookVerificationError("missing event id")
    if not event_type:
        raise WebhookVerificationError("missing event type")

    body_bytes = _as_bytes(body)

    # 2) Signature — HMAC-SHA256 over "{timestamp}.{body}", constant-time compare.
    signing_input = _as_bytes(f"{int(timestamp)}.") + body_bytes
    expected = hmac.new(_as_bytes(secret), signing_input, sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise WebhookVerificationError("signature mismatch")

    # 3) Freshness — reject stale (or future-skewed) timestamps.
    now_epoch = int(now.timestamp())
    if abs(now_epoch - int(timestamp)) > max_skew_seconds:
        raise WebhookVerificationError("timestamp outside allowed skew")

    # 4) Event-type allowlist.
    if event_type not in allowed_event_types:
        raise WebhookVerificationError(f"event type not allowed: {event_type}")

    # 5) Replay prevention / idempotency.
    if event_id in seen_ids:
        raise WebhookVerificationError("replayed event id")
    seen_ids.add(event_id)

    return VerifiedWebhookEvent(
        event_id=event_id,
        event_type=event_type,
        timestamp=int(timestamp),
        body=body_bytes,
    )
