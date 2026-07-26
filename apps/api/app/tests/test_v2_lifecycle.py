from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, AuditEvent, StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.domain import DeploymentStatus, validate_transition
from app.v1.models import AgentApiKey, AgentVersion, IdempotencyRecord, User, Vault, VaultRiskLimits
from app.v1.services import create_agent_identity


OWNER = "0x" + "a" * 40
OTHER = "0x" + "b" * 40
OWNER_TOKEN = "v2-lifecycle-owner-token"
OTHER_TOKEN = "v2-lifecycle-other-token"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "admin_token", "v2-lifecycle-admin")
    monkeypatch.setattr(settings, "agent_key_pepper", "v2-lifecycle-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 19)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        session.add_all([
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=expires_at,
            ),
            UserSession(
                address=OTHER,
                token_hash=_hash(OTHER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=expires_at,
            ),
        ])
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


def headers(key: str, *, other: bool = False) -> dict[str, str]:
    token = OTHER_TOKEN if other else OWNER_TOKEN
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key}


def aggregate_payload(**risk_overrides) -> dict:
    risk = {
        "max_leverage": "2.5",
        "max_position_notional": "1000",
        "max_position_pct_nav": "0.25",
        "max_total_exposure_pct_nav": "2.5",
        "max_market_exposure_pct_nav": "0.5",
        "max_daily_loss_pct": "0.05",
        "max_drawdown_pct": "0.20",
        "max_order_notional": "250",
        "max_orders_per_minute": 10,
        "max_slippage_bps": 25,
        "minimum_liquidity": "100000",
        "allowed_markets": ["BTC-PERP"],
        "allowed_order_types": ["market", "limit"],
        "cooldown_seconds": 5,
        "close_only": False,
    }
    risk.update(risk_overrides)
    return {
        "identity": {
            "name": "Runtime Cat",
            "slug": "runtime-cat",
            "ticker": "RCAT",
            "description": "A paper runtime agent",
            "visibility": "private",
            "agent_type": "custom",
        },
        "version": {
            "version_number": 1,
            "version_label": "initial",
            "strategy_type": "custom",
            "strategy_config": {"market": "BTC-PERP"},
            "runtime_protocol_version": "3.0",
        },
        "vault": {"name": "Runtime Cat Vault", "capacity": "10000", "base_asset": "USDC"},
        "risk_limits": risk,
        "deployment": {"environment": "paper", "mode": "paper", "spec_hash": "spec-v1"},
    }


def create_aggregate(client, key: str = "aggregate-create-1", **risk_overrides) -> dict:
    response = client.post(
        "/v1/agents", json=aggregate_payload(**risk_overrides), headers=headers(key)
    )
    assert response.status_code == 201, response.text
    return response.json()


def flat_payload(**overrides) -> dict:
    payload = {
        "name": "Flat Cat",
        "slug": "flat-cat",
        "ticker": "FCAT",
        "description": "Phase 1 compatible agent",
        "visibility": "private",
        "agent_type": "custom",
    }
    payload.update(overrides)
    return payload


@pytest.mark.parametrize("payload", [aggregate_payload(), flat_payload()])
def test_agent_creation_rejects_admin_token_without_persisting_an_admin_owner(client, payload):
    response = client.post(
        "/v1/agents",
        json=payload,
        headers={
            "X-Admin-Token": "v2-lifecycle-admin",
            "Idempotency-Key": "admin-must-not-create",
        },
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "wallet session required"
    with Session(client.engine) as session:
        assert session.exec(select(StrategyAgent)).all() == []
        assert session.exec(select(User).where(User.wallet_address == "admin")).all() == []
        assert session.exec(select(AuditEvent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_flat_creation_rejects_changed_payload_idempotency_reuse_transactionally(client):
    first = client.post(
        "/v1/agents",
        json=flat_payload(),
        headers=headers("flat-payload-bound"),
    )
    assert first.status_code == 201, first.text

    changed = client.post(
        "/v1/agents",
        json=flat_payload(name="Changed Flat Cat"),
        headers=headers("flat-payload-bound"),
    )
    assert changed.status_code == 409
    assert changed.json()["code"] == "IDEMPOTENCY_CONFLICT"

    with Session(client.engine) as session:
        agent = session.exec(select(StrategyAgent)).one()
        claim = session.exec(select(IdempotencyRecord)).one()
        audits = session.exec(
            select(AuditEvent).where(AuditEvent.action == "agent.create")
        ).all()
        assert agent.name == "Flat Cat"
        assert claim.status == "completed"
        assert claim.resource_id == str(agent.id)
        assert len(audits) == 1


def test_flat_creation_same_key_concurrency_creates_one_transactional_resource(tmp_path):
    database = tmp_path / "flat-agent-race.db"
    engine = create_engine(
        f"sqlite:///{database.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    SQLModel.metadata.create_all(engine)
    start = threading.Barrier(2)
    outcomes: list[tuple[str, object]] = []
    outcomes_lock = threading.Lock()

    def create() -> None:
        try:
            with Session(engine) as session:
                start.wait(timeout=10)
                record = create_agent_identity(
                    session,
                    wallet_address=OWNER,
                    name="Concurrent Flat Cat",
                    slug="concurrent-flat-cat",
                    ticker="CFC",
                    description="same-key race",
                    visibility="private",
                    idempotency_key="flat-same-key-race",
                )
                outcome = ("success", record.id)
        except Exception as error:  # pragma: no cover - assertion reports unexpected failures
            outcome = ("unexpected", repr(error))
        with outcomes_lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=create) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    assert [kind for kind, _ in outcomes] == ["success", "success"], outcomes
    assert len({resource_id for _, resource_id in outcomes}) == 1
    with Session(engine) as session:
        assert len(session.exec(select(StrategyAgent)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1
        assert session.exec(select(IdempotencyRecord)).one().status == "completed"
        assert len(
            session.exec(select(AuditEvent).where(AuditEvent.action == "agent.create")).all()
        ) == 1


def test_aggregate_creation_rolls_back_every_row_on_invalid_risk(client):
    response = client.post(
        "/v1/agents",
        json=aggregate_payload(max_leverage="999"),
        headers=headers("aggregate-risk-fail"),
    )
    assert response.status_code == 422
    assert "platform maximum" in response.text
    with Session(client.engine) as session:
        assert session.exec(select(StrategyAgent)).all() == []
        assert session.exec(select(AgentVersion)).all() == []
        assert session.exec(select(Vault)).all() == []
        assert session.exec(select(VaultRiskLimits)).all() == []
        assert session.exec(select(AgentDeployment)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_aggregate_creation_rejects_negative_vault_capacity_without_partial_rows(client):
    payload = aggregate_payload()
    payload["vault"]["capacity"] = "-1"
    response = client.post(
        "/v1/agents", json=payload, headers=headers("aggregate-vault-fail")
    )
    assert response.status_code == 422
    with Session(client.engine) as session:
        assert session.exec(select(StrategyAgent)).all() == []
        assert session.exec(select(Vault)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_aggregate_creation_returns_and_persists_exact_nested_resources(client):
    aggregate = create_aggregate(client)
    assert set(aggregate) == {"agent", "version", "vault", "risk_limits", "deployment"}
    assert aggregate["version"]["agent_id"] == aggregate["agent"]["id"]
    assert aggregate["vault"]["agent_id"] == aggregate["agent"]["id"]
    assert aggregate["risk_limits"]["vault_id"] == aggregate["vault"]["id"]
    assert aggregate["deployment"]["agent_version_id"] == aggregate["version"]["id"]
    with Session(client.engine) as session:
        stored_deployment = session.get(AgentDeployment, aggregate["deployment"]["id"])
        assert stored_deployment.route_version_id is None
    assert aggregate["deployment"]["status"] == "pending"
    with Session(client.engine) as session:
        assert len(session.exec(select(StrategyAgent)).all()) == 1
        assert len(session.exec(select(AgentVersion)).all()) == 1
        assert len(session.exec(select(Vault)).all()) == 1
        assert len(session.exec(select(VaultRiskLimits)).all()) == 1
        assert len(session.exec(select(AgentDeployment)).all()) == 1


def test_aggregate_creation_uses_durable_payload_bound_idempotency(client):
    first = create_aggregate(client, "aggregate-durable-1")
    replay = client.post(
        "/v1/agents", json=aggregate_payload(), headers=headers("aggregate-durable-1")
    )
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    changed = aggregate_payload()
    changed["identity"]["name"] = "Changed"
    conflict = client.post(
        "/v1/agents", json=changed, headers=headers("aggregate-durable-1")
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert session.exec(select(StrategyAgent)).one().id == first["agent"]["id"]


def test_public_owner_and_admin_reads_follow_visibility_and_publication(client):
    private = create_aggregate(client)
    agent_id = private["agent"]["id"]
    assert client.get(f"/v1/agents/{agent_id}").status_code == 404
    assert client.get(f"/v1/agents/{agent_id}", headers=headers("unused-read")).status_code == 200
    assert client.get(
        f"/v1/agents/{agent_id}", headers={"X-Admin-Token": "v2-lifecycle-admin"}
    ).status_code == 200
    assert client.get(
        f"/v1/agents/{agent_id}", headers=headers("unused-foreign", other=True)
    ).status_code == 404

    published = client.patch(
        f"/v1/agents/{agent_id}",
        json={"visibility": "public"},
        headers=headers("publish-agent-1"),
    )
    assert published.status_code == 200, published.text
    assert published.json()["published_at"] is not None
    assert client.get(f"/v1/agents/{agent_id}").status_code == 200


def test_other_owner_cannot_patch_agent(client):
    agent_id = create_aggregate(client)["agent"]["id"]
    response = client.patch(
        f"/v1/agents/{agent_id}",
        json={"name": "stolen"},
        headers=headers("other-owner-edit", other=True),
    )
    assert response.status_code == 404


def test_versions_are_owner_listed_durable_and_activated_payload_is_immutable(client):
    aggregate = create_aggregate(client)
    agent_id = aggregate["agent"]["id"]
    created = client.post(
        f"/v1/agents/{agent_id}/versions",
        json={"version_number": 2, "version_label": "candidate", "strategy_config": {"a": 1}},
        headers=headers("version-create-durable"),
    )
    assert created.status_code == 201, created.text
    version = created.json()
    replay = client.post(
        f"/v1/agents/{agent_id}/versions",
        json={"version_number": 2, "version_label": "candidate", "strategy_config": {"a": 1}},
        headers=headers("version-create-durable"),
    )
    assert replay.status_code == 409
    listed = client.get(f"/v1/agents/{agent_id}/versions", headers=headers("unused-list"))
    assert [item["version_number"] for item in listed.json()] == [1, 2]
    activated = client.post(
        f"/v1/agents/{agent_id}/versions/{version['id']}/activate",
        headers=headers("activate-version-durable"),
    )
    assert activated.status_code == 200, activated.text
    immutable = client.post(
        f"/v1/agents/{agent_id}/versions",
        json={"version_number": 2, "version_label": "mutated", "strategy_config": {"a": 2}},
        headers=headers("version-mutated-payload"),
    )
    assert immutable.status_code == 409


def test_version_from_another_owned_agent_is_hidden_on_activation(client):
    first = create_aggregate(client)
    second_payload = aggregate_payload()
    second_payload["identity"].update(name="Second Cat", slug="second-cat", ticker="SCAT")
    second = client.post(
        "/v1/agents", json=second_payload, headers=headers("aggregate-create-second")
    )
    assert second.status_code == 201, second.text
    response = client.post(
        f"/v1/agents/{second.json()['agent']['id']}/versions/"
        f"{first['version']['id']}/activate",
        headers=headers("activate-foreign-version"),
    )
    assert response.status_code == 404


def test_deployments_are_owner_created_listed_and_durable(client):
    aggregate = create_aggregate(client)
    agent_id = aggregate["agent"]["id"]
    version_id = aggregate["version"]["id"]
    payload = {
        "agent_version_id": version_id,
        "environment": "paper",
        "mode": "paper",
        "spec_hash": "spec-restart",
    }
    created = client.post(
        f"/v1/agents/{agent_id}/deployments",
        json=payload,
        headers=headers("deployment-create-durable"),
    )
    assert created.status_code == 201, created.text
    replay = client.post(
        f"/v1/agents/{agent_id}/deployments",
        json=payload,
        headers=headers("deployment-create-durable"),
    )
    assert replay.status_code == 409
    listed = client.get(f"/v1/agents/{agent_id}/deployments", headers=headers("unused-list"))
    assert len(listed.json()) == 2


def test_deployment_creation_rejects_zero_agent_version_id(client):
    aggregate = create_aggregate(client)
    response = client.post(
        f"/v1/agents/{aggregate['agent']['id']}/deployments",
        json={
            "agent_version_id": 0,
            "environment": "paper",
            "mode": "paper",
            "spec_hash": "zero-version-must-not-fallback",
        },
        headers=headers("deployment-zero-version"),
    )
    assert response.status_code == 422
    with Session(client.engine) as session:
        assert len(session.exec(select(AgentDeployment)).all()) == 1
        assert len(
            session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.idempotency_key == "deployment-zero-version"
                )
            ).all()
        ) == 0


def test_new_deployment_atomically_supersedes_old_runtime_and_revokes_its_keys(client):
    aggregate = create_aggregate(client)
    agent_id = aggregate["agent"]["id"]
    old_deployment_id = aggregate["deployment"]["id"]
    with Session(client.engine) as session:
        old = session.get(AgentDeployment, old_deployment_id)
        assert old is not None
        old.status = "running"
        session.add(old)
        session.commit()

    activated = client.post(
        f"/v1/agents/{agent_id}/versions/{aggregate['version']['id']}/activate",
        headers=headers("supersession-activate-version"),
    )
    assert activated.status_code == 200, activated.text

    issued = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=headers("supersession-old-key"),
        json={
            "deployment_id": old_deployment_id,
            "scopes": ["market:read", "vault:read", "positions:read", "risk:read"],
        },
    )
    assert issued.status_code == 201, issued.text

    created = client.post(
        f"/v1/agents/{agent_id}/deployments",
        headers=headers("supersession-new-deployment"),
        json={
            "agent_version_id": aggregate["version"]["id"],
            "environment": "paper",
            "mode": "paper",
            "spec_hash": "superseding-spec",
        },
    )

    assert created.status_code == 201, created.text
    with Session(client.engine) as session:
        old = session.get(AgentDeployment, old_deployment_id)
        key = session.get(AgentApiKey, issued.json()["id"])
        assert old is not None and old.status == "stopped"
        assert old.stopped_at is not None
        assert key is not None and key.revoked_at is not None
        active = session.exec(
            select(AgentDeployment).where(
                AgentDeployment.agent_id == agent_id,
                AgentDeployment.environment == "paper",
                AgentDeployment.status.notin_(("stopped", "killed", "failed")),
            )
        ).all()
        assert [item.id for item in active] == [created.json()["id"]]


def test_owner_can_read_current_risk_limits_for_developer_setup(client):
    aggregate = create_aggregate(client)

    response = client.get(
        f"/v1/vaults/{aggregate['vault']['id']}/risk-limits",
        headers=headers("risk-limits-read"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["vault_id"] == aggregate["vault"]["id"]
    assert response.json()["allowed_markets"] == ["BTC-PERP"]


def test_owner_gets_one_backend_attested_developer_runtime_projection(client):
    aggregate = create_aggregate(client)
    agent_id = aggregate["agent"]["id"]
    activated = client.post(
        f"/v1/agents/{agent_id}/versions/{aggregate['version']['id']}/activate",
        headers=headers("developer-projection-activate"),
    )
    assert activated.status_code == 200, activated.text

    response = client.get(
        f"/v1/agents/{agent_id}/developer-runtime",
        headers=headers("developer-projection-read"),
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "version": activated.json(),
        "deployment": aggregate["deployment"],
        "risk_limits": aggregate["risk_limits"],
        "protocol_version": "3.0",
        "sdk_version": "0.3.0",
        "compatibility": "SUPPORTED",
        "agent_version_number": 1,
    }


@pytest.mark.parametrize("initial", ["running", "degraded", "disconnected"])
def test_owner_pause_and_resume_transitions_are_durable(client, initial):
    aggregate = create_aggregate(client)
    agent_id = aggregate["agent"]["id"]
    deployment_id = aggregate["deployment"]["id"]
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, deployment_id)
        deployment.status = initial
        session.add(deployment)
        session.commit()

    paused = client.post(
        f"/v1/agents/{agent_id}/pause", headers=headers(f"pause-{initial}-durable")
    )
    assert paused.status_code == 200, paused.text
    assert paused.json()["status"] == "paused"
    assert client.post(
        f"/v1/agents/{agent_id}/pause", headers=headers(f"pause-{initial}-durable")
    ).status_code == 409
    resumed = client.post(
        f"/v1/agents/{agent_id}/resume", headers=headers(f"resume-{initial}-durable")
    )
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "starting"


def test_pause_ignores_terminal_deployments_when_an_active_one_exists(client):
    aggregate = create_aggregate(client)
    agent_id = aggregate["agent"]["id"]
    with Session(client.engine) as session:
        active = session.get(AgentDeployment, aggregate["deployment"]["id"])
        active.status = "running"
        session.add(active)
        session.add(AgentDeployment(
            agent_id=agent_id,
            route_version_id=None,
            agent_version_id=aggregate["version"]["id"],
            spec_hash="terminal-spec",
            owner_address=OWNER,
            idempotency_key="terminal-deployment",
            mode="paper",
            environment="paper",
            status="killed",
        ))
        session.commit()
        terminal = session.exec(
            select(AgentDeployment).where(
                AgentDeployment.idempotency_key == "terminal-deployment"
            )
        ).one()
        assert terminal.route_version_id is None
        assert terminal.agent_version_id == aggregate["version"]["id"]
    response = client.post(
        f"/v1/agents/{agent_id}/pause", headers=headers("pause-with-terminal")
    )
    assert response.status_code == 200, response.text
    assert response.json()["id"] == aggregate["deployment"]["id"]


def test_pending_deployment_may_become_running_on_first_heartbeat():
    assert validate_transition(DeploymentStatus.PENDING, DeploymentStatus.RUNNING) == DeploymentStatus.RUNNING
