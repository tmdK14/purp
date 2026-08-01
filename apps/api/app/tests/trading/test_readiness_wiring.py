"""Plan 4 readiness wiring: DB-backed ports fail closed; open only on records."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
from app.trading.compliance.eligibility import EligibilityService
from app.trading.notifications.email_verification import issue_verification, verify
from app.trading.notifications.push_verification import (
    record_successful_test,
    register_subscription,
)
from app.trading.readiness import (
    ClosedEligibilityPort,
    ClosedNotificationReadinessPort,
    DbEligibilityPort,
    DbNotificationReadinessPort,
    PRODUCTION_ELIGIBILITY,
    PRODUCTION_NOTIFICATION,
)

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def test_production_defaults_are_closed():
    assert isinstance(PRODUCTION_ELIGIBILITY, ClosedEligibilityPort)
    assert isinstance(PRODUCTION_NOTIFICATION, ClosedNotificationReadinessPort)
    assert PRODUCTION_ELIGIBILITY.is_eligible(agent_id="a", environment="mainnet") is False
    assert PRODUCTION_NOTIFICATION.email_ready(agent_id="a") is False
    assert PRODUCTION_NOTIFICATION.push_ready(agent_id="a") is False


def test_db_eligibility_port_fails_closed_without_record(session):
    port = DbEligibilityPort(session, resolve_user=lambda a: 1, now_fn=lambda: NOW)
    assert port.is_eligible(agent_id="agent-1", environment="mainnet") is False


def test_db_eligibility_port_opens_only_on_current_approved(session):
    EligibilityService().record_decision(
        session, environment="mainnet", user_id=1, state="APPROVED",
        provider="fixture", provider_event_id="e1", eligibility_policy_version=1,
        expires_at=NOW + timedelta(days=1),
    )
    port = DbEligibilityPort(session, resolve_user=lambda a: 1, now_fn=lambda: NOW)
    assert port.is_eligible(agent_id="agent-1", environment="mainnet") is True
    # Unresolvable user -> fail closed.
    port2 = DbEligibilityPort(session, resolve_user=lambda a: None, now_fn=lambda: NOW)
    assert port2.is_eligible(agent_id="agent-1", environment="mainnet") is False


def test_db_notification_port_fails_closed_then_opens(session):
    port = DbNotificationReadinessPort(
        session, environment="mainnet", resolve_user=lambda a: 1, now_fn=lambda: NOW
    )
    assert port.email_ready(agent_id="a") is False
    assert port.push_ready(agent_id="a") is False

    # Verify an email and a push subscription for user 1.
    raw = "tok-123"
    issue_verification(
        session, user_id=1, environment="mainnet", email="u@example.com",
        token=raw, expires_at=NOW + timedelta(hours=1), now=NOW,
    )
    verify(session, user_id=1, environment="mainnet", token=raw, now=NOW)
    register_subscription(
        session, user_id=1, environment="mainnet", provider="webpush",
        endpoint_ref="dev-1", now=NOW,
    )
    record_successful_test(
        session, environment="mainnet", provider="webpush", endpoint_ref="dev-1", now=NOW,
    )

    assert port.email_ready(agent_id="a") is True
    assert port.push_ready(agent_id="a") is True
