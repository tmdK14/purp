"""Plan 5 comms routes: eligibility refresh (fail-closed), push register/test."""
from __future__ import annotations

import pytest

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_comms import router


@pytest.fixture()
def h():
    return Harness(router)


def test_eligibility_refresh_fails_closed(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.post("/v1/live/eligibility/refresh?environment=mainnet",
               headers={"Idempotency-Key": "elig-123456"})
    assert r.status_code == 200
    # The production provider is fail-closed -> never APPROVED.
    assert r.json()["state"] in ("PROVIDER_UNAVAILABLE", "UNKNOWN")
    assert r.json()["state"] != "APPROVED"


def test_push_register_then_test_then_ready(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    reg = c.post("/v1/live/push-subscriptions?environment=mainnet",
                 json={"provider": "webpush", "endpoint_ref": "dev-1"},
                 headers={"Idempotency-Key": "preg-123456"})
    assert reg.status_code == 201
    assert c.get("/v1/live/push-subscriptions?environment=mainnet").json()["ready"] is False
    test = c.post("/v1/live/push-subscriptions/test?environment=mainnet",
                  json={"provider": "webpush", "endpoint_ref": "dev-1"},
                  headers={"Idempotency-Key": "ptest-123456"})
    assert test.status_code == 200
    ready = c.get("/v1/live/push-subscriptions?environment=mainnet").json()
    assert ready["ready"] is True and ready["tested_device_count"] == 1


def test_email_readiness_fails_closed(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    assert c.get("/v1/live/email-readiness?environment=mainnet").json()["verified"] is False


def test_push_register_requires_idempotency_key(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.post("/v1/live/push-subscriptions?environment=mainnet",
               json={"provider": "webpush", "endpoint_ref": "dev-1"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_push_test_cannot_forge_another_users_device(h):
    victim = h.seed_user(address="0xvictim")
    attacker = h.seed_user(address="0xattacker")
    # Victim registers a device.
    vc = h.client(as_address="0xvictim")
    vc.post("/v1/live/push-subscriptions?environment=mainnet",
            json={"provider": "webpush", "endpoint_ref": "victim-dev"},
            headers={"Idempotency-Key": "vreg-123456"})
    # Attacker (knowing the endpoint_ref) tries to mark the victim's device TESTED.
    ac = h.client(as_address="0xattacker")
    r = ac.post("/v1/live/push-subscriptions/test?environment=mainnet",
                json={"provider": "webpush", "endpoint_ref": "victim-dev"},
                headers={"Idempotency-Key": "atest-123456"})
    assert r.status_code == 422  # not found for this user -> rejected
    # The victim's device must NOT be TESTED (readiness not forged).
    assert vc.get("/v1/live/push-subscriptions?environment=mainnet").json()["ready"] is False


def test_push_revoke_cannot_target_another_users_device(h):
    h.seed_user(address="0xvictim"); h.seed_user(address="0xattacker")
    vc = h.client(as_address="0xvictim")
    vc.post("/v1/live/push-subscriptions?environment=mainnet",
            json={"provider": "webpush", "endpoint_ref": "vd"}, headers={"Idempotency-Key": "vr-123456"})
    record_successful = vc.post("/v1/live/push-subscriptions/test?environment=mainnet",
                                json={"provider": "webpush", "endpoint_ref": "vd"},
                                headers={"Idempotency-Key": "vt-123456"})
    assert vc.get("/v1/live/push-subscriptions?environment=mainnet").json()["ready"] is True
    ac = h.client(as_address="0xattacker")
    ac.post("/v1/live/push-subscriptions/revoke?environment=mainnet",
            json={"provider": "webpush", "endpoint_ref": "vd"}, headers={"Idempotency-Key": "arv-123456"})
    # Victim's device is still TESTED (attacker could not revoke it).
    assert vc.get("/v1/live/push-subscriptions?environment=mainnet").json()["ready"] is True
