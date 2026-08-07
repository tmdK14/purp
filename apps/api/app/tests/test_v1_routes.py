from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, AuditEvent, UserSession
from app.services.auth import _hash
from app.v1.models import AgentApiKey, Vault
from app.v1.money import q


OWNER = "0x" + "a" * 40
TOKEN = "v1-owner-token"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "agent_key_pepper", "phase1-route-test-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserSession(
            address=OWNER,
            token_hash=_hash(TOKEN),
            scopes="account:read,account:trade",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.commit()

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module
    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def headers(key: str = "request-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}", "Idempotency-Key": key}


def create_agent(client, key: str = "agent-create-1") -> dict:
    response = client.post(
        "/v1/agents",
        headers=headers(key),
        json={
            "name": "Risk Cat",
            "slug": "risk-cat",
            "ticker": "RCAT",
            "description": "Paper-only risk-managed agent",
            "visibility": "public",
            "agent_type": "custom",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _seed_vault(client, agent_id: int, *, status: str = "draft", **overrides) -> int:
    """Insert a Vault directly.

    Plan 1 archived the paper vault estate and disabled the ``POST
    /v1/agents/{id}/vaults`` creation endpoint (409 EXECUTION_DISABLED). ``Vault``
    itself is a live V1 model (not one of the archived paper models), so seeding
    a pre-existing vault row is the supported way to exercise the still-live
    state-transition and risk-limit endpoints that operate on an existing vault.
    """
    values = dict(
        agent_id=agent_id, name="Seeded Vault", mode="restricted_live", status=status,
        capacity=q(Decimal("100000.25")), share_price=q(Decimal("1")),
        deposits_enabled=True, withdrawals_enabled=True,
    )
    values.update(overrides)
    with Session(client.engine) as session:
        vault = Vault(**values)
        session.add(vault)
        session.commit()
        session.refresh(vault)
        return vault.id


def test_v1_agent_creation_is_authenticated_and_idempotent(client):
    assert client.post("/v1/agents", json={}).status_code == 401
    first = create_agent(client)
    second = create_agent(client)
    assert first["id"] == second["id"]
    assert first["status"] == "draft"


def test_backend_feature_flag_blocks_agent_creation(client, monkeypatch):
    monkeypatch.setattr(settings, "agent_creation_enabled", False)
    response = client.post(
        "/v1/agents",
        headers=headers("flag-disabled"),
        json={"name": "Nope", "slug": "nope", "agent_type": "custom"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "feature disabled: agent_creation_enabled"


def test_agent_creation_flag_also_blocks_legacy_launchpad_adapter(client, monkeypatch):
    monkeypatch.setattr(settings, "agent_creation_enabled", False)
    response = client.post(
        "/launchpad/agents",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"goal_text": "paper trade BTC", "idempotency_key": "legacy-create-1"},
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "feature disabled: agent_creation_enabled"


def test_versions_keys_and_vaults_use_v1_contracts(client):
    agent = create_agent(client)
    version_response = client.post(
        f"/v1/agents/{agent['id']}/versions",
        headers=headers("version-create-1"),
        json={"version_number": 1, "strategy_type": "custom", "strategy_config": {"market": "BTC"}},
    )
    assert version_response.status_code == 201, version_response.text
    version = version_response.json()
    activated = client.post(
        f"/v1/agents/{agent['id']}/versions/{version['id']}/activate",
        headers=headers("version-activate-1"),
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["activated_at"] is not None

    with Session(client.engine) as session:
        deployment = AgentDeployment(
            agent_id=agent["id"],
            route_version_id=1,
            agent_version_id=version["id"],
            spec_hash="phase1-route-adapter",
            owner_address=OWNER,
            idempotency_key="phase1-route-deployment",
            environment="restricted_live",
            mode="restricted_live",
            status="running",
        )
        session.add(deployment)
        session.commit()
        session.refresh(deployment)
        deployment_id = deployment.id

    key_response = client.post(
        f"/v1/agents/{agent['id']}/api-keys",
        headers=headers("api-key-create-1"),
        json={
            "deployment_id": deployment_id,
            "scopes": ["runtime:read", "runtime:heartbeat"],
            "environment": "restricted_live",
        },
    )
    assert key_response.status_code == 201, key_response.text
    plaintext = key_response.json()["plaintext"]
    assert plaintext.startswith("purp_")
    with Session(client.engine) as session:
        stored = session.exec(select(AgentApiKey)).one()
        assert plaintext not in str(stored.model_dump())

    # The V1 paper-vault management routes (create / read / state / risk-limits)
    # were removed with the paper-mode contract; their 404 behaviour is proven
    # by app/tests/trading/test_no_v1_vault_paper_mode.py.


def test_runtime_contract_is_versioned_tagged_paper_only_and_runtime_authenticated(client):
    response = client.get("/v1/runtime/capabilities")
    assert response.status_code == 401
    assert response.json()["code"] == "RUNTIME_AUTH_REQUIRED"
    operation = app.openapi()["paths"]["/v1/runtime/capabilities"]["get"]
    assert operation["tags"] == ["runtime"]
    assert "paper" in operation["description"].lower()
    schema = app.openapi()["components"]["schemas"]["RuntimeCapabilitiesOut"]
    assert "paper_only" in schema["required"]
