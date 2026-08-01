"""Plan 5 read routes: authorization, projections, cross-owner rejection."""
from __future__ import annotations

import pytest

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_read import router


@pytest.fixture()
def h():
    return Harness(router)


def test_list_agents_only_returns_owned(h):
    uid = h.seed_user(address="0xowner")
    other = h.seed_user(address="0xother")
    a1 = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    h.seed_agent(owner_user_id=other, owner_address="0xother")
    c = h.client(as_address="0xowner")
    r = c.get("/v1/live/agents")
    assert r.status_code == 200
    ids = [a["id"] for a in r.json()]
    assert ids == [a1]  # never the other owner's agent


def test_agent_detail_authorized(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", subaccount_index=3)
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == aid
    assert body["venue_account_index"] == 3
    assert body["state"]["environment"] == "mainnet"


def test_cross_owner_access_denied(h):
    uid = h.seed_user(address="0xowner")
    h.seed_user(address="0xattacker")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xattacker")
    r = c.get(f"/v1/live/agents/{aid}")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "AGENT_ACCESS_DENIED"


def test_unknown_agent_is_not_found(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get("/v1/live/agents/9999")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "AGENT_NOT_FOUND"


def test_readiness_is_mainnet_blocked_and_lists_external_gates(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", state="TESTNET_READY")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/readiness")
    assert r.status_code == 200
    body = r.json()
    assert body["readiness_state"] == "BLOCKED"
    assert body["display_state"] == "MAINNET_BLOCKED"
    codes = {b["code"] for b in body["blockers"]}
    assert "SIGNING_DOMAIN_VERIFICATION" in codes
    ext = [b for b in body["blockers"] if b["externally_verifiable"]]
    assert all(b["blocked_required"] and not b["user_action_available"] for b in ext)


def test_positions_balances_orders_fills_empty_ok(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    assert c.get(f"/v1/live/agents/{aid}/positions").json() == []
    assert c.get(f"/v1/live/agents/{aid}/balances").json() is None
    assert c.get(f"/v1/live/agents/{aid}/orders").json() == []
    assert c.get(f"/v1/live/agents/{aid}/fills").json() == []


def test_eligibility_fails_closed_unknown(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get("/v1/live/eligibility?environment=mainnet")
    assert r.status_code == 200
    assert r.json()["state"] == "UNKNOWN"  # fail closed, no decision on record


def test_notification_readiness_fails_closed(h):
    h.seed_user(address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get("/v1/live/notification-readiness?environment=mainnet")
    assert r.status_code == 200
    body = r.json()
    assert body["mainnet_notification_ready"] is False
    assert body["email"]["verified"] is False and body["push"]["ready"] is False
