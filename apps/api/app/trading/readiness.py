"""Plan 4 dependency interfaces — fail closed in production (Plan 3 item 9).

Eligibility, verified-email, and verified-push readiness are not implemented
until Plan 4. Their production defaults **fail closed** so consumer activation
remains unavailable at the end of Plan 3. They may be overridden only by
explicit test fixtures (unit/integration) and an isolated testnet config —
there is deliberately no production "temporarily allow" default.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@runtime_checkable
class EligibilityPort(Protocol):
    def is_eligible(self, *, agent_id: str, environment: str) -> bool: ...


@runtime_checkable
class NotificationReadinessPort(Protocol):
    def email_ready(self, *, agent_id: str) -> bool: ...

    def push_ready(self, *, agent_id: str) -> bool: ...


class ClosedEligibilityPort:
    """Production default: nobody is eligible until Plan 4 implements screening."""

    def is_eligible(self, *, agent_id: str, environment: str) -> bool:
        return False


class ClosedNotificationReadinessPort:
    """Production default: no channel is ready until Plan 4 implements it."""

    def email_ready(self, *, agent_id: str) -> bool:
        return False

    def push_ready(self, *, agent_id: str) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class FixtureReadiness:
    """Test/testnet-only override. Never a production default."""

    eligible: bool = False
    email: bool = False
    push: bool = False

    def is_eligible(self, *, agent_id: str, environment: str) -> bool:
        return self.eligible

    def email_ready(self, *, agent_id: str) -> bool:
        return self.email

    def push_ready(self, *, agent_id: str) -> bool:
        return self.push


# The production wiring MUST use the closed defaults.
PRODUCTION_ELIGIBILITY: EligibilityPort = ClosedEligibilityPort()
PRODUCTION_NOTIFICATION: NotificationReadinessPort = ClosedNotificationReadinessPort()
