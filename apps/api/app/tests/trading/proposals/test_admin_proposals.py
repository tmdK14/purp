"""Admin visibility for trade proposals (Plan 7, Phase 3A): authz, pagination,
filters, and sanitation (no secrets/keys/hashes exposed)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401  registers tables + immutability guard
import app.v1.models  # noqa: F401
from app.config import settings
from app.database import get_session
from app.main import app
from app.trading.models.proposals import TradeProposal

ADMIN_TOKEN = "phase3a-admin-read-token"
H = {"X-Admin-Token": ADMIN_TOKEN}
NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _proposal(*, suffix: str, environment: str, state: str, live_agent_id: int) -> TradeProposal:
    return TradeProposal(
        proposal_id="prop_" + suffix,
        live_agent_id=live_agent_id, agent_id=live_agent_id, strategy_version_id=1,
        environment=environment, market="ETH", market_id=2, side="buy",
        order_type="LIMIT", time_in_force="GOOD_TILL_TIME", quantity=Decimal("1.5"),
        client_order_id="p7-m-a1-r" + suffix,
        idempotency_key="idem-" + suffix,
        canonical_payload_hash="secrethash",
        state=state, generated_at=NOW, expires_at=NOW + timedelta(hours=1),
        created_at=NOW, updated_at=NOW,
    )


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    with Session(engine) as s:
        s.add(_proposal(suffix="one", environment="mainnet", state="PROPOSED", live_agent_id=1))
        s.add(_proposal(suffix="two", environment="testnet", state="APPROVED", live_agent_id=2))
        s.commit()

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_non_admin_denied(client):
    r = client.get("/v1/admin/proposals")
    assert r.status_code in (401, 403)


def test_admin_lists_paginated(client):
    r = client.get("/v1/admin/proposals?limit=1&offset=0", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 1 and body["limit"] == 1


def test_admin_filters_by_environment_and_state(client):
    r = client.get("/v1/admin/proposals?environment=testnet", headers=H)
    items = r.json()["items"]
    assert len(items) == 1 and items[0]["environment"] == "testnet"
    r2 = client.get("/v1/admin/proposals?state=PROPOSED", headers=H)
    assert all(i["state"] == "PROPOSED" for i in r2.json()["items"])
    r3 = client.get("/v1/admin/proposals?agent_id=2", headers=H)
    assert all(i["live_agent_id"] == 2 for i in r3.json()["items"])


def test_admin_response_is_sanitized(client):
    r = client.get("/v1/admin/proposals", headers=H)
    for item in r.json()["items"]:
        assert "idempotency_key" not in item
        assert "canonical_payload_hash" not in item
        assert "rationale" not in item
        assert "prepared_preview_json" not in item
        assert item["submission_disabled"] is True
