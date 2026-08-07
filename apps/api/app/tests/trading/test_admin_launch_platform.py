"""Plan 7 Phase 4 — admin launch-readiness + platform-risk read endpoints.

Both are admin-only (``X-Admin-Token``), read-only, and sanitized. Launch
readiness reports the gate list plus consistent totals, submission stays
disabled, and the overall verdict is NOT-READY. Platform risk configures no
thresholds. No secret/token material appears in either response.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app

ADMIN_TOKEN = "phase4-admin-launch-token"
H = {"X-Admin-Token": ADMIN_TOKEN}


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_launch_readiness_requires_admin(client):
    r = client.get("/v1/admin/launch-readiness")  # no token
    assert r.status_code in (401, 403)


def test_platform_risk_requires_admin(client):
    r = client.get("/v1/admin/platform-risk")  # no token
    assert r.status_code in (401, 403)


def test_launch_readiness_gates_totals_and_verdict(client):
    r = client.get("/v1/admin/launch-readiness", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()

    gates = body["gates"]
    assert gates and all({"name", "status", "reason"} <= set(g) for g in gates)
    # Totals partition the gate list exactly.
    assert body["pass_count"] + body["fail_count"] + body["unknown_count"] == len(gates)
    # Phase-invariant: submission disabled, and never READY while gates are open.
    assert body["submission_disabled"] is True
    assert body["overall_ready"] is False
    # blocking = FAIL gates, unresolved = UNKNOWN gates; disjoint by construction.
    assert set(body["blocking_gates"]).isdisjoint(set(body["unresolved_gates"]))


def test_platform_risk_admin_view_has_no_thresholds(client):
    r = client.get("/v1/admin/platform-risk", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["thresholds_configured"] is False
    # Empty DB -> zero aggregate signals.
    assert body["active_agents"] == 0
    assert body["stale_reconciliations"] == 0
    assert isinstance(body["notes"], list)


def test_responses_expose_no_secret_material(client):
    for path in ("/v1/admin/launch-readiness", "/v1/admin/platform-risk"):
        r = client.get(path, headers=H)
        assert r.status_code == 200, r.text
        text = r.text.lower()
        # The shared admin token must never be reflected in a response body.
        assert ADMIN_TOKEN.lower() not in text
        # No raw secret material of any kind (gate NAMES like "secret_scan" are
        # fine; actual key/credential markers are not).
        for banned in ("-----begin", "password", "kek=", "signer_token="):
            assert banned not in text
