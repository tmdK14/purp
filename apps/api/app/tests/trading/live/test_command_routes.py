"""Plan 5 command routes: idempotency, mainnet-block (no override), fail-closed."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.tests.trading.live._harness import Harness
from app.v1.live.routes_commands import router as cmd_router
from app.v1.live.routes_read import router as read_router


@pytest.fixture()
def h():
    return Harness(cmd_router)


def _client_with_both(h, address):
    # Mount both routers on one app sharing the harness session + principal.
    from app.database import get_session
    from app.services.auth import Principal, require_wallet_principal
    app = FastAPI()
    app.include_router(read_router)
    app.include_router(cmd_router)

    def _session():
        yield h.session

    def _principal():
        return Principal(address=address.lower(), scopes=frozenset({"*"}), session_id=1)

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[require_wallet_principal] = _principal
    return TestClient(app, raise_server_exceptions=True)


def test_create_draft_requires_idempotency_key(h):
    uid = h.seed_user(address="0xowner")
    from app.models import StrategyAgent
    sa = StrategyAgent(owner_address="0xowner", owner_user_id=uid, name="A")
    h.session.add(sa); h.session.commit(); h.session.refresh(sa)
    c = h.client(as_address="0xowner")
    # missing key -> 422 VALIDATION_ERROR
    r = c.post("/v1/live/agents", json={"environment": "testnet", "strategy_agent_id": sa.id})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "VALIDATION_ERROR"


def test_create_draft_is_idempotent(h):
    uid = h.seed_user(address="0xowner")
    from app.models import StrategyAgent
    sa = StrategyAgent(owner_address="0xowner", owner_user_id=uid, name="A")
    h.session.add(sa); h.session.commit(); h.session.refresh(sa)
    c = h.client(as_address="0xowner")
    hdr = {"Idempotency-Key": "draft-key-123"}
    body = {"environment": "testnet", "strategy_agent_id": sa.id}
    r1 = c.post("/v1/live/agents", json=body, headers=hdr)
    r2 = c.post("/v1/live/agents", json=body, headers=hdr)
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]  # same agent, not two
    from app.trading.models.live_agent import LiveAgent
    from sqlmodel import select
    assert len(h.session.exec(select(LiveAgent)).all()) == 1


def test_same_key_different_content_conflict(h):
    uid = h.seed_user(address="0xowner")
    from app.models import StrategyAgent
    sa = StrategyAgent(owner_address="0xowner", owner_user_id=uid, name="A")
    h.session.add(sa); h.session.commit(); h.session.refresh(sa)
    c = h.client(as_address="0xowner")
    hdr = {"Idempotency-Key": "draft-key-xyz"}
    c.post("/v1/live/agents", json={"environment": "testnet", "strategy_agent_id": sa.id}, headers=hdr)
    r = c.post("/v1/live/agents", json={"environment": "mainnet", "strategy_agent_id": sa.id}, headers=hdr)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_mainnet_activation_is_blocked_with_no_override(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="mainnet",
                       state="MAINNET_READY", subaccount_index=1)
    # Give the agent current version references so activation reaches the
    # readiness gate (the real block) rather than a VERSION_STALE reject.
    from app.trading.models.live_agent import LiveAgent
    la = h.session.get(LiveAgent, aid)
    la.active_strategy_version_id = 100
    la.active_mandate_version_id = 200
    h.session.add(la); h.session.commit()
    c = _client_with_both(h, "0xowner")
    body = {"environment": "mainnet", "strategy_version_id": 100, "mandate_version_id": 200,
            "effective_risk_authorization_id": 1, "confirmations": {}}
    r = c.post(f"/v1/live/agents/{aid}/activation", json=body, headers={"Idempotency-Key": "act-123456"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "MAINNET_BLOCKED"  # external gates unmet, no override


def test_funding_intent_fails_closed_registry_unverified(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="testnet",
                       subaccount_index=2)
    c = h.client(as_address="0xowner")
    body = {"amount_base_units": 20000000, "intent_nonce": "n1", "user_wallet": "0xowner"}
    r = c.post(f"/v1/live/agents/{aid}/funding/intents", json=body,
               headers={"Idempotency-Key": "fund-123456"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "CONTRACT_REGISTRY_UNVERIFIED"


def test_halt_is_always_available(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="mainnet",
                       state="ACTIVE", subaccount_index=1)
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/halt", json={"reason": "user stop"},
               headers={"Idempotency-Key": "halt-123456"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_command_cross_owner_denied(h):
    uid = h.seed_user(address="0xowner")
    h.seed_user(address="0xattacker")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="mainnet",
                       state="ACTIVE", subaccount_index=1)
    c = h.client(as_address="0xattacker")
    r = c.post(f"/v1/live/agents/{aid}/halt", json={"reason": "x"},
               headers={"Idempotency-Key": "halt-777777"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "AGENT_ACCESS_DENIED"


def test_halt_persists_incident_and_progress_reflects_it(h):
    from app.database import get_session
    from app.services.auth import Principal, require_wallet_principal
    from app.trading.models.signer import HaltIncident
    from app.v1.live.routes_emergency import router as emergency_router
    from sqlmodel import select
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="mainnet",
                       state="ACTIVE", subaccount_index=1)
    app = FastAPI()
    app.include_router(cmd_router)
    app.include_router(emergency_router)
    app.dependency_overrides[get_session] = lambda: (yield h.session)
    app.dependency_overrides[require_wallet_principal] = lambda: Principal(
        address="0xowner", scopes=frozenset({"*"}), session_id=1)
    c = TestClient(app, raise_server_exceptions=True)
    r = c.post(f"/v1/live/agents/{aid}/halt", json={"reason": "user stop"},
               headers={"Idempotency-Key": "halt-persist-1"})
    assert r.status_code == 200
    # An authoritative open HaltIncident was recorded (not a fake success).
    incidents = h.session.exec(
        select(HaltIncident).where(HaltIncident.live_agent_id == aid)
    ).all()
    assert len(incidents) == 1
    assert incidents[0].trigger == "USER_KILL_SWITCH" and incidents[0].resolved is False
    # halt/progress reflects the open incident.
    prog = c.get(f"/v1/live/agents/{aid}/halt/progress").json()
    assert prog["resolved"] is False and prog["state"] == "HALTED"
