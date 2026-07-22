from __future__ import annotations

import importlib
import inspect
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent
from app.v1.credentials import generate_agent_key
from app.v1.models import AgentApiKey, AgentVersion, RuntimeEvent, User


OWNER = "0x" + "7" * 40
BOOT_ID = "boot-000000000001"
NEW_BOOT_ID = "boot-000000000002"


def heartbeat_module():
    try:
        return importlib.import_module("app.v1.heartbeat")
    except ModuleNotFoundError:
        pytest.fail("heartbeat service is not implemented")


def health_module():
    try:
        return importlib.import_module("app.jobs.runtime_health")
    except ModuleNotFoundError:
        pytest.fail("runtime health monitor is not implemented")


def runtime_headers(credential: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "2.0",
        "X-Purp-SDK-Version": "0.2.0",
        "X-Purp-Runtime-Version": "heartbeat-tests/1.0",
        "X-Purp-Agent-Version": "1",
    }


def heartbeat_payload(
    *,
    sequence: int = 9,
    runtime_boot_id: str = BOOT_ID,
    runtime_status: str = "healthy",
    metadata: dict | None = None,
) -> dict:
    return {
        "runtime_boot_id": runtime_boot_id,
        "sequence": sequence,
        "runtime_status": runtime_status,
        "runtime_language": "python/3.14",
        "strategy_status": "evaluating",
        "uptime_seconds": 90,
        "metadata": metadata or {"worker": "one"},
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "heartbeat-test-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 4)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")

    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Heartbeat Cat",
            slug="heartbeat-cat",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="2.0",
            activated_at=datetime.now(timezone.utc),
        )
        session.add(version)
        session.flush()
        agent.current_version_id = version.id
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="heartbeat-spec",
            owner_address=OWNER,
            idempotency_key="heartbeat-deployment",
            mode="paper",
            environment="paper",
            status="running",
            state_version=3,
            runtime_boot_id=BOOT_ID,
            heartbeat_sequence=8,
        )
        session.add_all([agent, deployment])
        session.commit()
        session.refresh(deployment)

        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=["heartbeat:write"],
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        seeded = {
            "agent_id": agent.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "runtime_key": generated.plaintext,
        }

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    value.runtime_headers = runtime_headers(generated.plaintext)
    yield value
    app.dependency_overrides.clear()
    value.close()


def set_deployment(client, **values) -> AgentDeployment:
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        for field, value in values.items():
            setattr(deployment, field, value)
        session.add(deployment)
        session.commit()
        session.refresh(deployment)
        return deployment


def database_time(client) -> datetime:
    with Session(client.engine) as session:
        return heartbeat_module().database_now(session)


@pytest.mark.parametrize(
    ("initial", "expected", "close_only", "must_stop"),
    [
        ("pending", "running", False, False),
        ("starting", "running", False, False),
        ("running", "running", False, False),
        ("degraded", "running", False, False),
        ("disconnected", "running", False, False),
        ("paused", "paused", True, False),
        ("stopping", "stopping", True, True),
    ],
)
def test_heartbeat_enforces_complete_nonterminal_restoration_graph(
    client, initial, expected, close_only, must_stop
):
    before = set_deployment(
        client,
        status=initial,
        last_heartbeat_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        last_heartbeat_persisted_at=datetime.now(timezone.utc) - timedelta(minutes=10),
    )

    response = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deployment_state"] == expected
    assert body["close_only"] is close_only
    assert body["must_stop"] is must_stop
    assert body["next_heartbeat_seconds"] == settings.runtime_heartbeat_interval_seconds
    expected_version = before.state_version + (initial != expected)
    assert body["state_version"] == expected_version
    with Session(client.engine) as session:
        stored = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert stored.status == expected
        assert stored.state_version == expected_version


def test_degraded_heartbeat_restores_running_with_exactly_one_transition_event(client):
    set_deployment(
        client,
        status="degraded",
        last_heartbeat_at=datetime.now(timezone.utc) - timedelta(seconds=50),
        last_heartbeat_persisted_at=datetime.now(timezone.utc) - timedelta(seconds=50),
    )

    response = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(sequence=9),
    )

    assert response.status_code == 200, response.text
    assert response.json()["deployment_state"] == "running"
    with Session(client.engine) as session:
        event_row = session.exec(
            select(RuntimeEvent).where(RuntimeEvent.event_type == "deployment.running")
        ).one()
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert event_row.transition_from == "degraded"
        assert event_row.transition_to == "running"
        assert event_row.state_version == deployment.state_version == 4
        assert event_row.credential_id == client.seeded["credential_id"]


@pytest.mark.parametrize("terminal", ["stopped", "killed"])
def test_permanently_terminal_heartbeat_rejects_and_revokes_all_active_keys(
    client, terminal
):
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = terminal
        sibling = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=deployment.id,
            key_prefix=f"sibling-{terminal}",
            key_hash=f"sibling-hash-{terminal}",
            scopes=["heartbeat:write"],
            environment="paper",
            digest_algorithm="HMAC_SHA256",
            pepper_version=4,
            credential_schema_version=2,
        )
        session.add_all([deployment, sibling])
        session.commit()
        session.refresh(sibling)
        sibling_id = sibling.id

    response = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "DEPLOYMENT_UNAVAILABLE"
    with Session(client.engine) as session:
        assert session.get(AgentApiKey, client.seeded["credential_id"]).revoked_at is not None
        assert session.get(AgentApiKey, sibling_id).revoked_at is not None


def test_failed_heartbeat_rejects_without_revoking_keys(client):
    set_deployment(client, status="failed")

    response = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "DEPLOYMENT_UNAVAILABLE"
    with Session(client.engine) as session:
        assert session.get(AgentApiKey, client.seeded["credential_id"]).revoked_at is None


@pytest.mark.parametrize("sequence", [7, 8])
def test_same_boot_requires_strictly_increasing_sequence(client, sequence):
    response = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(sequence=sequence),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert client.seeded["runtime_key"] not in response.text


def test_new_boot_resets_sequence_epoch_then_accepts_monotonic_sequence(client):
    accepted = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(runtime_boot_id=NEW_BOOT_ID, sequence=3),
    )
    next_heartbeat = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(runtime_boot_id=NEW_BOOT_ID, sequence=4),
    )

    assert accepted.status_code == 200, accepted.text
    assert next_heartbeat.status_code == 200, next_heartbeat.text
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert deployment.runtime_boot_id == NEW_BOOT_ID
        # Sequence is part of the controlled projection. The second heartbeat is
        # accepted against persisted three but does not defeat the 30-second write
        # throttle solely to advance this projection field.
        assert deployment.heartbeat_sequence == 3


def test_first_authenticated_connection_accepts_nonzero_sequence(client):
    set_deployment(
        client,
        status="pending",
        runtime_boot_id="",
        heartbeat_sequence=None,
        last_heartbeat_persisted_at=None,
    )

    response = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(sequence=23),
    )

    assert response.status_code == 200, response.text
    assert response.json()["deployment_state"] == "running"
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert deployment.runtime_boot_id == BOOT_ID
        assert deployment.heartbeat_sequence == 23


def test_projection_writes_are_throttled_and_metadata_is_bounded_and_redacted(client):
    now = database_time(client)
    set_deployment(
        client,
        last_heartbeat_at=now,
        last_heartbeat_persisted_at=now,
        runtime_language="old-language",
        runtime_metadata={"old": True},
    )
    secret = "purp_test_abcdefghijk_" + "x" * 43

    throttled = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(sequence=9, metadata={"authorization": secret}),
    )
    assert throttled.status_code == 200, throttled.text
    with Session(client.engine) as session:
        stored = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert stored.last_heartbeat_at == now.replace(tzinfo=None)
        assert stored.runtime_language == "old-language"
        assert stored.runtime_metadata == {"old": True}
        assert stored.heartbeat_sequence == 8

    set_deployment(
        client,
        last_heartbeat_persisted_at=now - timedelta(
            seconds=settings.runtime_heartbeat_persist_seconds + 1
        ),
    )
    persisted = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(
            sequence=10,
            metadata={"authorization": secret, "oversized": "z" * 10_000},
        ),
    )

    assert persisted.status_code == 200, persisted.text
    with Session(client.engine) as session:
        stored = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert stored.runtime_language == "python/3.14"
        assert stored.heartbeat_sequence == 10
        assert secret not in str(stored.runtime_metadata)
        assert "[REDACTED]" in str(stored.runtime_metadata)
        assert len(stored.runtime_metadata["metadata"]["oversized"]) < 10_000


def test_degraded_runtime_error_is_persisted_immediately_but_bounded(client):
    now = database_time(client)
    set_deployment(
        client,
        last_heartbeat_at=now,
        last_heartbeat_persisted_at=now,
        last_error="",
    )
    payload = heartbeat_payload(sequence=9, runtime_status="degraded")
    payload["strategy_status"] = "Authorization: Bearer secret " + "x" * 45

    response = client.post(
        "/v1/runtime/heartbeat", headers=client.runtime_headers, json=payload
    )

    assert response.status_code == 200, response.text
    with Session(client.engine) as session:
        last_error = session.get(
            AgentDeployment, client.seeded["deployment_id"]
        ).last_error
        assert "secret" not in last_error
        assert len(last_error) <= 80


def test_healthy_samples_are_persisted_at_most_once_per_interval(client):
    now = database_time(client)
    set_deployment(
        client,
        last_heartbeat_at=now,
        last_heartbeat_persisted_at=now,
        last_healthy_sample_at=now,
    )
    first = client.post(
        "/v1/runtime/heartbeat",
        headers=client.runtime_headers,
        json=heartbeat_payload(sequence=9),
    )
    assert first.status_code == 200, first.text
    with Session(client.engine) as session:
        assert session.exec(
            select(RuntimeEvent).where(RuntimeEvent.event_type == "runtime.heartbeat")
        ).all() == []

    set_deployment(
        client,
        last_heartbeat_persisted_at=now - timedelta(seconds=31),
        last_healthy_sample_at=now - timedelta(
            seconds=settings.runtime_healthy_sample_seconds + 1
        ),
    )
    for sequence in (10, 11):
        response = client.post(
            "/v1/runtime/heartbeat",
            headers=client.runtime_headers,
            json=heartbeat_payload(sequence=sequence),
        )
        assert response.status_code == 200, response.text

    with Session(client.engine) as session:
        samples = session.exec(
            select(RuntimeEvent).where(RuntimeEvent.event_type == "runtime.heartbeat")
        ).all()
        assert len(samples) == 1
        assert samples[0].credential_id == client.seeded["credential_id"]


def test_database_now_is_read_from_the_database_clock(client):
    statements: list[str] = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement.lower())

    event.listen(client.engine, "before_cursor_execute", capture)
    try:
        with Session(client.engine) as session:
            value = heartbeat_module().database_now(session)
    finally:
        event.remove(client.engine, "before_cursor_execute", capture)

    assert isinstance(value, datetime)
    assert any(
        "current_timestamp" in statement or "now(" in statement
        for statement in statements
    )


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect()])
def test_guarded_transition_sql_uses_status_state_version_and_returning(dialect):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    statement = health_module()._transition_statement(
        deployment_id=7,
        expected_status="running",
        expected_version=4,
        target_status="degraded",
        now=now,
    )
    compiled = str(statement.compile(dialect=dialect)).lower()

    assert "update agent_deployments" in compiled
    assert "agent_deployments.status =" in compiled
    assert "agent_deployments.state_version =" in compiled
    assert "returning" in compiled


def test_two_monitors_emit_one_transition(client):
    heartbeat = heartbeat_module()
    health = health_module()
    with Session(client.engine) as session:
        now = heartbeat.database_now(session)
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = "running"
        deployment.state_version = 12
        deployment.last_heartbeat_at = now - timedelta(
            seconds=settings.runtime_degraded_seconds + 1
        )
        session.add(deployment)
        session.commit()

        first = health.transition_stale_deployments_once(session)
        second = health.transition_stale_deployments_once(session)
        events = session.exec(
            select(RuntimeEvent).where(RuntimeEvent.event_type == "deployment.degraded")
        ).all()
        session.refresh(deployment)

    assert first == 1
    assert second == 0
    assert deployment.status == "degraded"
    assert deployment.state_version == 13
    assert len(events) == 1
    assert events[0].state_version == 13


def test_monitor_only_performs_declared_edges(client):
    heartbeat = heartbeat_module()
    health = health_module()
    with Session(client.engine) as session:
        now = heartbeat.database_now(session)
        primary = session.get(AgentDeployment, client.seeded["deployment_id"])
        primary.status = "degraded"
        primary.last_heartbeat_at = now - timedelta(
            seconds=settings.runtime_disconnected_seconds + 1
        )
        session.add(primary)
        for index, status in enumerate(
            ["pending", "starting", "paused", "stopping", "disconnected"], start=1
        ):
            session.add(
                AgentDeployment(
                    agent_id=client.seeded["agent_id"],
                    route_version_id=None,
                    agent_version_id=1,
                    spec_hash=f"monitor-{status}",
                    owner_address=OWNER,
                    idempotency_key=f"monitor-{status}-{index}",
                    mode="paper",
                    environment="paper",
                    status=status,
                    last_heartbeat_at=now - timedelta(hours=1),
                )
            )
        session.commit()

        changed = health.transition_stale_deployments_once(session)
        rows = session.exec(
            select(AgentDeployment).where(
                AgentDeployment.idempotency_key.like("monitor-%")
            )
        ).all()
        session.refresh(primary)

    assert changed == 1
    assert primary.status == "disconnected"
    assert {row.status for row in rows} == {
        "pending",
        "starting",
        "paused",
        "stopping",
        "disconnected",
    }


def test_runtime_health_loop_is_owned_once_by_application_lifespan():
    import app.main as main_module

    source = inspect.getsource(main_module.lifespan)
    assert source.count("asyncio.create_task(runtime_health_loop())") == 1
    assert source.count("runtime_health_task.cancel()") == 1
