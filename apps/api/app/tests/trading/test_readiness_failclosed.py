"""Plan 4 readiness dependencies must fail closed in production (Plan 3 item 9)."""
from app.trading.readiness import (
    ClosedEligibilityPort,
    ClosedNotificationReadinessPort,
    FixtureReadiness,
    PRODUCTION_ELIGIBILITY,
    PRODUCTION_NOTIFICATION,
)


def test_production_eligibility_is_closed():
    assert PRODUCTION_ELIGIBILITY.is_eligible(agent_id="a", environment="mainnet") is False
    assert isinstance(PRODUCTION_ELIGIBILITY, ClosedEligibilityPort)


def test_production_notification_is_closed():
    assert PRODUCTION_NOTIFICATION.email_ready(agent_id="a") is False
    assert PRODUCTION_NOTIFICATION.push_ready(agent_id="a") is False
    assert isinstance(PRODUCTION_NOTIFICATION, ClosedNotificationReadinessPort)


def test_fixture_override_is_test_only_and_explicit():
    r = FixtureReadiness(eligible=True, email=True, push=True)
    assert r.is_eligible(agent_id="a", environment="testnet") is True
    assert r.email_ready(agent_id="a") is True
    assert r.push_ready(agent_id="a") is True
    # Default fixture is still closed.
    d = FixtureReadiness()
    assert d.is_eligible(agent_id="a", environment="testnet") is False
