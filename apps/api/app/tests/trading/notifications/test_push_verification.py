"""Push verification: register, test, revoke, multi-device, readiness."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.trading.notifications import push_verification as pv

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
ENV = "testnet"
PROVIDER = "fcm"


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _register(session, endpoint, user_id=1):
    return pv.register_subscription(
        session,
        user_id=user_id,
        environment=ENV,
        provider=PROVIDER,
        endpoint_ref=endpoint,
        now=NOW,
    )


def test_registered_subscription_is_pending_and_not_ready(session):
    rec = _register(session, "dev-a")
    assert rec.status == pv.PENDING
    assert pv.is_push_ready(session, 1, ENV, NOW) is False


def test_successful_test_makes_ready(session):
    _register(session, "dev-a")
    rec = pv.record_successful_test(
        session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW
    )
    assert rec.status == pv.TESTED
    assert rec.last_tested_at == NOW
    assert pv.is_push_ready(session, 1, ENV, NOW) is True


def test_revoke_removes_readiness(session):
    _register(session, "dev-a")
    pv.record_successful_test(
        session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW
    )
    rec = pv.revoke(session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW)
    assert rec.status == pv.REVOKED
    assert rec.revoked_at == NOW
    assert pv.is_push_ready(session, 1, ENV, NOW) is False


def test_multiple_devices_one_revoked_still_ready(session):
    _register(session, "dev-a")
    _register(session, "dev-b")
    pv.record_successful_test(
        session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW
    )
    pv.record_successful_test(
        session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-b", now=NOW
    )
    pv.revoke(session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW)
    # dev-b remains TESTED so the user stays push-ready.
    assert pv.is_push_ready(session, 1, ENV, NOW) is True


def test_replace_device_revokes_old_and_adds_pending(session):
    _register(session, "dev-old")
    pv.record_successful_test(
        session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-old", now=NOW
    )
    result = pv.replace_device(
        session,
        user_id=1,
        environment=ENV,
        provider=PROVIDER,
        old_endpoint_ref="dev-old",
        new_endpoint_ref="dev-new",
        now=NOW,
    )
    assert result.revoked is not None
    assert result.revoked.status == pv.REVOKED
    assert result.registered.status == pv.PENDING
    # New device is not yet tested, old one revoked -> not ready.
    assert pv.is_push_ready(session, 1, ENV, NOW) is False


def test_cannot_test_revoked_subscription(session):
    _register(session, "dev-a")
    pv.revoke(session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW)
    with pytest.raises(ValueError):
        pv.record_successful_test(
            session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW
        )


def test_readiness_isolated_per_user(session):
    _register(session, "dev-a", user_id=1)
    pv.record_successful_test(
        session, environment=ENV, provider=PROVIDER, endpoint_ref="dev-a", now=NOW
    )
    assert pv.is_push_ready(session, 1, ENV, NOW) is True
    assert pv.is_push_ready(session, 2, ENV, NOW) is False
