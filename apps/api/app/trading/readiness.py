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


# The production wiring MUST use the closed defaults. The Plan 4 DB-backed
# adapters below are opt-in and themselves fail closed; they are installed only
# once real, validated records exist (see the Plan 4 completion report). The
# defaults here are NOT swapped.
PRODUCTION_ELIGIBILITY: EligibilityPort = ClosedEligibilityPort()
PRODUCTION_NOTIFICATION: NotificationReadinessPort = ClosedNotificationReadinessPort()


# --------------------------------------------------------------------------- #
# Plan 4 — real, DB-backed readiness adapters (fail closed).
#
# These delegate to the compliance and notification services. They return True
# ONLY when a current authoritative record exists (eligibility APPROVED and not
# expired; a verified email; a tested, non-revoked push subscription). Any error,
# missing record, or provider-unavailable state fails closed to False. They do
# not weaken the production defaults; production wiring must validate a real
# record before installing them.
# --------------------------------------------------------------------------- #
class DbEligibilityPort:
    """Eligibility from the authoritative decision ledger. Fail closed."""

    def __init__(self, session, *, resolve_user, now_fn) -> None:
        self._session = session
        self._resolve_user = resolve_user
        self._now_fn = now_fn

    def is_eligible(self, *, agent_id: str, environment: str) -> bool:
        try:
            from app.trading.compliance.eligibility import (
                EligibilityService,
                EligibilityState,
            )

            user_id = self._resolve_user(agent_id)
            if user_id is None:
                return False
            state = EligibilityService().current_state(
                self._session, user_id=user_id, environment=environment,
                now=self._now_fn(),
            )
            return state == EligibilityState.APPROVED
        except Exception:
            return False  # fail closed on any error


class DbNotificationReadinessPort:
    """Email/push readiness from the authoritative verification records. Fail
    closed. Bound to one environment (mainnet readiness is per-environment)."""

    def __init__(self, session, *, environment, resolve_user, now_fn) -> None:
        self._session = session
        self._environment = environment
        self._resolve_user = resolve_user
        self._now_fn = now_fn

    def email_ready(self, *, agent_id: str) -> bool:
        try:
            from app.trading.notifications.email_verification import is_email_ready

            user_id = self._resolve_user(agent_id)
            if user_id is None:
                return False
            return bool(
                is_email_ready(
                    self._session, user_id=user_id,
                    environment=self._environment, now=self._now_fn(),
                )
            )
        except Exception:
            return False

    def push_ready(self, *, agent_id: str) -> bool:
        try:
            from app.trading.notifications.push_verification import is_push_ready

            user_id = self._resolve_user(agent_id)
            if user_id is None:
                return False
            return bool(
                is_push_ready(
                    self._session, user_id=user_id,
                    environment=self._environment, now=self._now_fn(),
                )
            )
        except Exception:
            return False
