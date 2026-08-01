"""**TEST-ONLY** deterministic in-memory notification providers (Plan 4).

These stand-ins capture what would have been sent so tests can assert on it, and
can be configured to fail (permanently or retryably). They perform no network
I/O and must **never** be wired into a production deployment — production uses
the fail-closed defaults in :mod:`app.trading.notifications.providers.ports`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .ports import SendError, SendReceipt


@dataclass(slots=True)
class CapturedSend:
    """A single captured send (metadata only — never raw PII payloads)."""

    channel: str
    event_type: str
    incident_id: str
    material_state_version: int
    user_id: Optional[int]


@dataclass(slots=True)
class RecordingSender:
    """Test-only NotificationSenderPort that records sends or fails on demand.

    Configure ``fail_with`` (a reason code) to make every send raise; set
    ``retryable`` to control whether that failure is transient. When succeeding,
    each send is appended to ``sent`` and returns a deterministic receipt.
    """

    provider: str = "fixture"
    fail_with: Optional[str] = None
    retryable: bool = False
    sent: list[CapturedSend] = field(default_factory=list)
    _seq: int = 0

    def send(
        self,
        *,
        channel: str,
        event_type: str,
        incident_id: str,
        material_state_version: int,
        user_id: Optional[int],
    ) -> SendReceipt:
        if self.fail_with is not None:
            raise SendError(self.fail_with, retryable=self.retryable)
        self._seq += 1
        self.sent.append(
            CapturedSend(
                channel=channel,
                event_type=event_type,
                incident_id=incident_id,
                material_state_version=material_state_version,
                user_id=user_id,
            )
        )
        return SendReceipt(
            provider=self.provider,
            provider_reference=f"{self.provider}-ref-{self._seq}",
        )


@dataclass(slots=True)
class FakeEmailProvider:
    """Test-only EmailProviderPort capturing sends (reference-only, no bodies)."""

    provider: str = "fixture-email"
    fail_with: Optional[str] = None
    retryable: bool = False
    sent: list[tuple[str, str, str]] = field(default_factory=list)
    _seq: int = 0

    def send(self, *, recipient_ref: str, subject_ref: str, body_ref: str) -> SendReceipt:
        if self.fail_with is not None:
            raise SendError(self.fail_with, retryable=self.retryable)
        self._seq += 1
        self.sent.append((recipient_ref, subject_ref, body_ref))
        return SendReceipt(self.provider, f"{self.provider}-{self._seq}")


@dataclass(slots=True)
class FakePushProvider:
    """Test-only PushProviderPort capturing sends (reference-only, no payloads)."""

    provider: str = "fixture-push"
    fail_with: Optional[str] = None
    retryable: bool = False
    sent: list[tuple[str, str]] = field(default_factory=list)
    _seq: int = 0

    def send(self, *, endpoint_ref: str, payload_ref: str) -> SendReceipt:
        if self.fail_with is not None:
            raise SendError(self.fail_with, retryable=self.retryable)
        self._seq += 1
        self.sent.append((endpoint_ref, payload_ref))
        return SendReceipt(self.provider, f"{self.provider}-{self._seq}")
