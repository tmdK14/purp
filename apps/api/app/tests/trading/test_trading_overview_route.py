"""Plan 7 Phase 3F backend — the owner-scoped trading overview route.

Asserts submission is always disabled, no venue execution data is fabricated,
the honest aggregate fields are present, mode is MANUAL, and ownership is
enforced. Uses the shared live Harness.
"""
from __future__ import annotations

import pytest

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_overview import router


@pytest.fixture()
def h():
    return Harness(router)


def test_overview_is_honest_and_non_submitting(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/overview")
    assert r.status_code == 200, r.text
    body = r.json()

    # Non-submitting phase guarantees.
    assert body["submission_disabled"] is True
    assert body["execution_data_available"] is False
    assert body["open_venue_orders"] is None  # never fabricated
    assert body["positions"] is None
    assert body["mode"] == "MANUAL"

    # Honest aggregate fields present.
    assert body["agent_id"] == aid
    assert body["proposal_count"] == 0
    assert body["approved_count"] == 0
    assert body["prepared_not_submitted"] == 0
    assert body["open_proposals"] == 0
    assert body["risk_decision"] == "ALLOW"
    assert body["risk_summary"]
    assert body["reconciliation_health"] == "HEALTHY"
    assert body["emergency_stop_active"] is False


def test_overview_rejects_cross_owner(h):
    uid = h.seed_user(address="0xowner")
    h.seed_user(address="0xattacker")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xattacker")
    r = c.get(f"/v1/live/agents/{aid}/overview")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "AGENT_ACCESS_DENIED"
