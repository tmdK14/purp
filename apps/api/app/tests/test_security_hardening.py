"""Security-hardening regression tests (Phase 6 WS1).

This file accumulates tests for each hardening task as they land. Sections
are kept separate so later tasks (M-series items) can append without
disturbing earlier coverage.
"""
from __future__ import annotations

import inspect

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import StrategyAgent
from app.services import auth as auth_mod
from app.v1 import routes as routes_mod
from app.v1.models import User


# ---------------------------------------------------------------------------
# Task 2 (M3): constant-time admin-token comparison
# ---------------------------------------------------------------------------

ADMIN_TOKEN = "task2-admin-token-abc123"


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)

    with Session(engine) as session:
        owner = User(wallet_address="0x" + "a" * 40)
        session.add(owner)
        session.flush()
        private_agent = StrategyAgent(
            owner_address=owner.wallet_address,
            owner_wallet_address=owner.wallet_address,
            owner_user_id=owner.id,
            name="Private Agent",
            slug="task2-private-agent",
            visibility="private",
        )
        session.add(private_agent)
        session.commit()
        session.refresh(owner)
        session.refresh(private_agent)
        seeded = {"owner_id": owner.id, "private_agent_id": private_agent.id}

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.seeded = seeded
    yield value
    app.dependency_overrides.clear()


def _grant_body() -> dict:
    return {"user_id": 999999, "amount": "10.00", "note": "task2"}


def test_admin_token_compared_constant_time():
    """services/auth.py:102 (require_principal) must not use `==` for the
    highest-privilege credential comparison."""
    src = inspect.getsource(auth_mod.require_principal)
    assert "compare_digest" in src, "admin token must use hmac.compare_digest"
    assert "== settings.admin_token" not in src, "must not use == for admin token"


def test_optional_principal_admin_token_compared_constant_time():
    """v1/routes.py:163 (_optional_principal) mirrors the same admin-token
    check and must use the identical constant-time pattern."""
    src = inspect.getsource(routes_mod._optional_principal)
    assert "compare_digest" in src, "admin token must use hmac.compare_digest"
    assert "== settings.admin_token" not in src, "must not use == for admin token"


def test_admin_token_behavior_preserved(client):
    """require_principal site: correct token authorizes, wrong token is
    rejected, and an unset admin token never authorizes."""
    correct = client.post(
        "/v1/admin/paper-grants",
        json=_grant_body(),
        headers={
            "X-Admin-Token": ADMIN_TOKEN,
            "Idempotency-Key": "task2-admin-grant-key-1",
        },
    )
    # Reaches the handler past the admin gate; fails later only because the
    # target user does not exist.
    assert correct.status_code == 404, correct.text
    assert correct.json()["detail"] == "user not found"

    # A wrong token (no wallet bearer token either) never reaches the
    # handler at all -- require_principal itself rejects it.
    wrong = client.post(
        "/v1/admin/paper-grants",
        json=_grant_body(),
        headers={
            "X-Admin-Token": "not-the-admin-token",
            "Idempotency-Key": "task2-admin-grant-key-2",
        },
    )
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "wallet session required"


def test_admin_token_never_authorizes_when_unset(client, monkeypatch):
    """When settings.admin_token is empty, no header value (including an
    empty one) may grant admin access."""
    monkeypatch.setattr(settings, "admin_token", "")

    for header_value in (ADMIN_TOKEN, "", "not-the-admin-token"):
        response = client.post(
            "/v1/admin/paper-grants",
            json=_grant_body(),
            headers={
                "X-Admin-Token": header_value,
                "Idempotency-Key": f"task2-admin-grant-empty-{header_value!r}",
            },
        )
        # No admin_token configured means the admin branch can never match;
        # falling through with no wallet bearer token is a 401, never admin.
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "wallet session required"


def test_optional_principal_admin_token_behavior_preserved(client):
    """_optional_principal site: correct admin token can read a private
    agent; a wrong (or missing) token cannot see it exists."""
    agent_id = client.seeded["private_agent_id"]

    correct = client.get(
        f"/v1/agents/{agent_id}", headers={"X-Admin-Token": ADMIN_TOKEN}
    )
    assert correct.status_code == 200, correct.text
    assert correct.json()["id"] == agent_id

    wrong = client.get(
        f"/v1/agents/{agent_id}", headers={"X-Admin-Token": "not-the-admin-token"}
    )
    assert wrong.status_code == 404

    missing = client.get(f"/v1/agents/{agent_id}")
    assert missing.status_code == 404


def test_optional_principal_admin_token_never_authorizes_when_unset(
    client, monkeypatch
):
    monkeypatch.setattr(settings, "admin_token", "")
    agent_id = client.seeded["private_agent_id"]

    for header_value in (ADMIN_TOKEN, "", "not-the-admin-token"):
        response = client.get(
            f"/v1/agents/{agent_id}", headers={"X-Admin-Token": header_value}
        )
        assert response.status_code == 404, response.text
