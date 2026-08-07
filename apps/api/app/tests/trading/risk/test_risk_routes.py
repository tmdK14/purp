"""Plan 7 Phase 3C — risk routes (owner-scoped) + admin risk views.

Owner routes are mounted via the shared live Harness; admin routes are exercised
through the real app with the machine admin token.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.config import settings
from app.database import get_session
from app.main import app
from app.tests.trading.live._harness import Harness
from app.trading.models.risk import RiskDecision
from app.v1.live.routes_risk import router

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
ADMIN_TOKEN = "phase3c-admin-token"
AH = {"X-Admin-Token": ADMIN_TOKEN}


@pytest.fixture()
def h():
    return Harness(router)


def _seed_decision(session, *, live_agent_id, rid="risk_one", decision="ALLOW", env="mainnet"):
    row = RiskDecision(
        risk_decision_id=rid, scope="AGENT", decision=decision,
        live_agent_id=live_agent_id, environment=env,
        reason_codes=["OK"], summary="All risk checks passed.",
        checks=[{"name": "emergency_stop", "passed": True}],
        created_at=NOW,
    )
    session.add(row)
    session.commit()
    return row


# --------------------------------------------------------------------------- #
# Owner-scoped routes
# --------------------------------------------------------------------------- #
def test_risk_status_allows_fresh_agent(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/risk/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["decision"] == "ALLOW"
    assert body["reason_codes"] == ["OK"]
    assert body["emergency_stop_active"] is False
    assert body["reconciliation_health"] == "HEALTHY"


def test_risk_decisions_paginated_and_visible(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    _seed_decision(h.session, live_agent_id=aid)
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/risk/decisions?limit=10&offset=0")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert body["limit"] == 10
    assert body["items"][0]["risk_decision_id"] == "risk_one"
    assert body["items"][0]["decision"] == "ALLOW"


def test_get_risk_decision_by_id_and_404(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    _seed_decision(h.session, live_agent_id=aid)
    c = h.client(as_address="0xowner")
    ok = c.get(f"/v1/live/agents/{aid}/risk/decisions/risk_one")
    assert ok.status_code == 200
    assert ok.json()["risk_decision_id"] == "risk_one"
    missing = c.get(f"/v1/live/agents/{aid}/risk/decisions/risk_nope")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "AGENT_NOT_FOUND"


def test_risk_routes_reject_cross_owner(h):
    uid = h.seed_user(address="0xowner")
    h.seed_user(address="0xattacker")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner")
    c = h.client(as_address="0xattacker")
    assert c.get(f"/v1/live/agents/{aid}/risk/status").status_code == 403
    assert c.get(f"/v1/live/agents/{aid}/risk/decisions").status_code == 403


# --------------------------------------------------------------------------- #
# Admin risk views
# --------------------------------------------------------------------------- #
@pytest.fixture()
def admin_client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    with Session(engine) as s:
        _seed_decision(s, live_agent_id=1, rid="risk_a", decision="ALLOW", env="mainnet")
        _seed_decision(s, live_agent_id=2, rid="risk_b", decision="HALT", env="testnet")

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_admin_risk_decisions_denied_without_token(admin_client):
    assert admin_client.get("/v1/admin/risk/decisions").status_code in (401, 403)


def test_admin_risk_decisions_paginated_and_sanitized(admin_client):
    r = admin_client.get("/v1/admin/risk/decisions?limit=1&offset=0", headers=AH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 1 and body["limit"] == 1
    for item in body["items"]:
        assert "checks" not in item  # raw checks not exposed in the admin list
        assert "idempotency_key" not in item
        assert "correlation_id" not in item
    r2 = admin_client.get("/v1/admin/risk/decisions?decision=HALT", headers=AH)
    assert all(i["decision"] == "HALT" for i in r2.json()["items"])


def test_admin_risk_status(admin_client):
    r = admin_client.get("/v1/admin/risk/status", headers=AH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["emergency_stop_active"] is False
    assert "unknown_proposals" in body and "stale_agents" in body
