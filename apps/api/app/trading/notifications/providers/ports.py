"""Notification provider ports and **fail-closed** production defaults (Plan 4).

No real email/push/SMS provider is bound in this repo. The production defaults
here refuse to send: they raise a :class:`SendError` (``retryable=False``) so a
misconfigured deployment can never silently emit — or silently drop — an
incident notification. A real provider is wired only by explicit deployment
configuration; deterministic in-memory stand-ins for tests live in
:mod:`app.trading.notifications.providers.fixtures`.

The dispatcher depends only on :class:`NotificationSenderPort`. The
:class:`EmailProviderPort` / :class:`PushProviderPort` protocols describe the
lower-level channel providers a concrete sender would compose.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class SendReceipt:
    """A successful send's provider identity and opaque reference (never PII)."""

    provider: str
    provider_reference: str


class SendError(Exception):
    """Raised by a provider/sender when a send fails.

    ``sanitized`` is a short, PII-free reason code safe to persist and log.
    ``retryable`` distinguishes a transient failure (RETRYABLE) from a permanent
    one (FAILED). The raw provider payload/response is deliberately never carried.
    """

    def __init__(self, sanitized: str, *, retryable: bool = False) -> None:
        self.sanitized = sanitized
        self.retryable = retryable
        super().__init__(sanitized)


@runtime_checkable
class EmailProviderPort(Protocol):
    def send(self, *, recipient_ref: str, subject_ref: str, body_ref: str) -> SendReceipt: ...


@runtime_checkable
class PushProviderPort(Protocol):
    def send(self, *, endpoint_ref: str, payload_ref: str) -> SendReceipt: ...


@runtime_checkable
class NotificationSenderPort(Protocol):
    """The port the incident dispatcher injects. Must raise SendError on failure."""

    def send(
        self,
        *,
        channel: str,
        event_type: str,
        incident_id: str,
        material_state_version: int,
        user_id: Optional[int],
    ) -> SendReceipt: ...


class ClosedEmailProvider:
    """Fail-closed production default: refuses to send any email."""

    def send(self, *, recipient_ref: str, subject_ref: str, body_ref: str) -> SendReceipt:
        raise SendError("email_provider_not_configured", retryable=False)


class ClosedPushProvider:
    """Fail-closed production default: refuses to send any push message."""

    def send(self, *, endpoint_ref: str, payload_ref: str) -> SendReceipt:
        raise SendError("push_provider_not_configured", retryable=False)


class ClosedNotificationSender:
    """Fail-closed production default sender: refuses to dispatch any channel."""

    def send(
        self,
        *,
        channel: str,
        event_type: str,
        incident_id: str,
        material_state_version: int,
        user_id: Optional[int],
    ) -> SendReceipt:
        raise SendError("notification_sender_not_configured", retryable=False)


# Production wiring MUST use these closed defaults until a real provider is bound.
PRODUCTION_EMAIL_PROVIDER: EmailProviderPort = ClosedEmailProvider()
PRODUCTION_PUSH_PROVIDER: PushProviderPort = ClosedPushProvider()
PRODUCTION_SENDER: NotificationSenderPort = ClosedNotificationSender()
