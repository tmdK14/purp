"""Plan 7 Phase 2 — admin-only read endpoints: authz, pagination, masking, honesty."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AuditEvent, StrategyAgent
from app.v1.models import AgentPrivyWallet, User

ADMIN_TOKEN = "phase2-admin-read-token"
H = {"X-Admin-Token": ADMIN_TOKEN}


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)

    with Session(engine) as s:
        s.add(User(wallet_address="0x" + "a" * 40, principal_type="HUMAN"))
        s.add(User(
            wallet_address="service-principal:testnet:ops", principal_type="SERVICE",
            is_service_principal=True, service_label="ops", service_environment="testnet",
        ))
        s.add(StrategyAgent(
            owner_address="0x" + "a" * 40, name="Alpha", ticker="ALP",
            slug="alpha", visibility="public", status="live",
        ))
        s.add(StrategyAgent(
            owner_address="0x" + "a" * 40, name="Beta", ticker="BET",
            slug="beta", visibility="private", status="draft",
        ))
        s.flush()
        s.add(AgentPrivyWallet(
            user_id=1, privy_wallet_id="pw-1", wallet_address="0x" + "b" * 40,
            environment="mainnet", policy_id="pol-1",
            ownership_type="APPLICATION_CONTROLLED", authorization_model="application-controlled",
            privy_user_id=None, agent_id=None, authorization_key_fingerprint="fp-abc123",
        ))
        s.add(AuditEvent(
            action="agent.edit", resource_type="agent", resource_id="1",
            actor_id="0x" + "a" * 40, before={"secret": "x"}, after={"secret": "y"},
        ))
        s.commit()

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# --- authorization ------------------------------------------------------------

def test_non_admin_denied(client):
    r = client.get("/v1/admin/principals")  # no token
    assert r.status_code in (401, 403)


def test_bad_token_denied(client):
    r = client.get("/v1/admin/principals", headers={"X-Admin-Token": "wrong"})
    assert r.status_code in (401, 403)


# --- principals ---------------------------------------------------------------

def test_principals_list_and_filter(client):
    r = client.get("/v1/admin/principals", headers=H)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    labels = {i["principal_type"] for i in body["items"]}
    assert labels == {"HUMAN", "SERVICE"}
    # masked, never full address
    for i in body["items"]:
        assert "aaaaaaaa" not in i["wallet_masked"]

    r2 = client.get("/v1/admin/principals?principal_type=SERVICE", headers=H)
    items = r2.json()["items"]
    assert len(items) == 1 and items[0]["is_service_principal"] is True


def test_principals_pagination(client):
    r = client.get("/v1/admin/principals?limit=1&offset=0", headers=H)
    body = r.json()
    assert len(body["items"]) == 1 and body["total"] == 2 and body["limit"] == 1


# --- wallets ------------------------------------------------------------------

def test_wallets_masked_and_typed(client):
    r = client.get("/v1/admin/wallets", headers=H)
    assert r.status_code == 200
    w = r.json()["items"][0]
    assert w["ownership_type"] == "APPLICATION_CONTROLLED"
    assert w["has_privy_user"] is False
    assert "bbbbbbbb" not in w["wallet_masked"]
    assert w["authorization_key_fingerprint"] == "fp-abc123"  # fingerprint, not key


# --- agents + lifecycle + visibility -----------------------------------------

def test_agents_lifecycle_and_visibility_filter(client):
    r = client.get("/v1/admin/agents", headers=H)
    assert r.status_code == 200
    by_name = {i["name"]: i for i in r.json()["items"]}
    assert by_name["Alpha"]["lifecycle"] == "ACTIVE"       # status 'live', no LiveAgent
    assert by_name["Alpha"]["execution_enabled"] is False  # submission disabled
    assert by_name["Beta"]["lifecycle"] == "DRAFT"
    assert by_name["Alpha"]["registration_state"] == "Not available in the current phase"

    r2 = client.get("/v1/admin/agents?visibility=private", headers=H)
    items = r2.json()["items"]
    assert len(items) == 1 and items[0]["name"] == "Beta"


# --- audit events sanitized ---------------------------------------------------

def test_audit_events_sanitized(client):
    r = client.get("/v1/admin/audit-events", headers=H)
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["action"] == "agent.edit"
    # before/after payloads must NOT be exposed
    assert "before" not in item and "after" not in item and "secret" not in str(item)


# --- subsystem availability honesty ------------------------------------------

def test_subsystems_honest_unavailable(client):
    r = client.get("/v1/admin/subsystems", headers=H)
    assert r.status_code == 200
    by = {s["subsystem"]: s for s in r.json()}
    assert by["vault_summary"]["available"] is False
    assert by["vault_summary"]["detail"] == "Not available in the current phase"
    assert by["live_agents"]["available"] is True
