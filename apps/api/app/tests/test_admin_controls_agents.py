"""TDD coverage for admin controls 1-2 (Phase 6 WS2 Task 6): agent pause/resume.

Pause must atomically pause every runtime-capable deployment of an agent
(all-or-nothing) and record admin-pause provenance on each. Resume must act
only on deployments carrying that provenance -- never on owner- or
risk-paused deployments -- and must never bypass the existing state-
transition validation.
"""
from __future__ import annotations

import secrets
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
from app.v1 import admin_routes
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.models import AgentApiKey, AgentVersion, IdempotencyRecord, User

ADMIN_TOKEN = "task6-machine-admin-token"
WALLET = "0x" + "a" * 40
VALID_REASON = "operator confirmed this admin action is required"


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task6-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task6-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app, raise_server_exceptions=False)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def _mint_admin_bearer(engine, *, wallet: str = WALLET) -> str:
    with Session(engine) as session:
        plaintext, _record = mint_admin_session(
            session, wallet_address=wallet, exchange_request_id=f"req-{secrets.token_hex(4)}",
        )
        return plaintext


def _mint_wallet_bearer(engine, *, address: str = WALLET) -> str:
    raw = "wallet-" + secrets.token_urlsafe(24)
    with Session(engine) as session:
        session.add(UserSession(
            address=address, token_hash=_hash(raw),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.commit()
    return raw


def _get_or_create_user(session: Session, wallet: str) -> User:
    existing = session.exec(select(User).where(User.wallet_address == wallet)).first()
    if existing is not None:
        return existing
    user = User(wallet_address=wallet)
    session.add(user)
    session.flush()
    return user


def _mint_runtime_credential(engine) -> str:
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Runtime Credential Agent", slug=f"runtime-cred-{secrets.token_hex(4)}",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1)
        session.add(version)
        session.flush()
        deployment = AgentDeployment(
            agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
            spec_hash="runtime-cred-spec", owner_address=WALLET,
            idempotency_key="runtime-cred-deploy", mode="restricted_live", environment="restricted_live",
            status="running",
        )
        session.add(deployment)
        session.flush()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id, deployment_id=deployment.id, key_prefix=generated.prefix,
            key_hash=generated.digest, scopes=["market:read", "heartbeat:write"],
            environment="restricted_live", digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        return generated.plaintext


def _seed_agent(
    engine,
    *,
    deployments: list[tuple[str, str]],
) -> tuple[int, list[int]]:
    """`deployments` is a list of (status, status_reason) pairs."""
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Task6 Agent", slug=f"task6-agent-{secrets.token_hex(4)}",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1)
        session.add(version)
        session.flush()
        deployment_ids: list[int] = []
        for index, (status, reason) in enumerate(deployments):
            deployment = AgentDeployment(
                agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
                spec_hash=f"task6-spec-{index}", owner_address=WALLET,
                idempotency_key=f"task6-seed-{secrets.token_hex(4)}",
                mode="restricted_live", environment="restricted_live", status=status, status_reason=reason,
            )
            session.add(deployment)
            session.flush()
            deployment_ids.append(deployment.id)
        session.commit()
        return agent.id, deployment_ids


def _headers(*, admin_token: str | None = None, bearer: str | None = None, key: str) -> dict[str, str]:
    headers = {"Idempotency-Key": key}
    if admin_token is not None:
        headers["X-Admin-Token"] = admin_token
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    return headers


def _body(reason: str = VALID_REASON, confirm: bool = True) -> dict:
    return {"reason": reason, "confirm": confirm}


# ---------------------------------------------------------------------------
# Control-specific: pause
# ---------------------------------------------------------------------------


def test_pause_pauses_all_runtime_capable_deployments(client):
    agent_id, deployment_ids = _seed_agent(
        client.engine,
        deployments=[("running", ""), ("degraded", ""), ("disconnected", "")],
    )
    resp = client.post(
        f"/v1/admin/agents/{agent_id}/pause",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task6-pause-all-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    assert sorted(resp.json()["paused_deployment_ids"]) == sorted(deployment_ids)

    with Session(client.engine) as session:
        for deployment_id in deployment_ids:
            deployment = session.get(AgentDeployment, deployment_id)
            assert deployment.status == "paused"
            assert deployment.status_reason == admin_routes.ADMIN_PAUSE_MARKER


def test_pause_is_atomic_all_or_nothing(client, monkeypatch):
    agent_id, deployment_ids = _seed_agent(
        client.engine,
        deployments=[("running", ""), ("degraded", "")],
    )

    original = admin_routes.validate_transition
    call_count = {"n": 0}

    def _flaky(current, target):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise admin_routes.InvalidStateTransition("simulated failure")
        return original(current, target)

    monkeypatch.setattr(admin_routes, "validate_transition", _flaky)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/pause",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task6-pause-atomic-1"),
        json=_body(),
    )
    assert resp.status_code == 500, resp.text

    with Session(client.engine) as session:
        for deployment_id in deployment_ids:
            deployment = session.get(AgentDeployment, deployment_id)
            assert deployment.status in ("running", "degraded")
            assert deployment.status_reason != admin_routes.ADMIN_PAUSE_MARKER
        claim = session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.idempotency_key == "task6-pause-atomic-1"
            )
        ).first()
        assert claim is None


def test_resume_only_resumes_admin_paused(client):
    agent_id, deployment_ids = _seed_agent(
        client.engine,
        deployments=[
            ("paused", admin_routes.ADMIN_PAUSE_MARKER),
            ("paused", "Paused by the owner."),
        ],
    )
    admin_deployment_id, owner_deployment_id = deployment_ids

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/resume",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task6-resume-only-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["resumed_deployment_ids"] == [admin_deployment_id]

    with Session(client.engine) as session:
        admin_deployment = session.get(AgentDeployment, admin_deployment_id)
        owner_deployment = session.get(AgentDeployment, owner_deployment_id)
        assert admin_deployment.status == "starting"
        assert owner_deployment.status == "paused"
        assert owner_deployment.status_reason == "Paused by the owner."


def test_resume_does_not_bypass_readiness_lock(client, monkeypatch):
    agent_id, deployment_ids = _seed_agent(
        client.engine,
        deployments=[("paused", admin_routes.ADMIN_PAUSE_MARKER)],
    )
    [deployment_id] = deployment_ids

    def _always_blocked(current, target):
        raise admin_routes.InvalidStateTransition("blocked by readiness/compatibility gate")

    monkeypatch.setattr(admin_routes, "validate_transition", _always_blocked)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/resume",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task6-resume-blocked-1"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["resumed_deployment_ids"] == []
    assert resp.json()["still_paused_deployment_ids"] == [deployment_id]

    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, deployment_id)
        assert deployment.status == "paused"


def test_resume_leaves_non_admin_paused_deployments_paused(client):
    agent_id, deployment_ids = _seed_agent(
        client.engine,
        deployments=[("paused", "Paused by risk engine.")],
    )
    [deployment_id] = deployment_ids

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/resume",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task6-resume-non-admin-1"),
        json=_body(),
    )
    assert resp.status_code == 409, resp.text

    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, deployment_id)
        assert deployment.status == "paused"
        assert deployment.status_reason == "Paused by risk engine."


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_reason_validation_rejected(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])

    too_short = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task6-reason-short-{action}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task6-reason-long-{action}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task6-reason-ctrl-{action}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task6-reason-confirm-{action}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_idempotent_replay_returns_stored_result_without_reapplying(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, deployment_ids = _seed_agent(client.engine, deployments=[(status, reason)])
    [deployment_id] = deployment_ids
    key = f"task6-replay-{action}"

    first = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    with Session(client.engine) as session:
        state_version_after_first = session.get(AgentDeployment, deployment_id).state_version

    second = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert second.status_code == 200, second.text
    first_body = first.json()
    second_body = second.json()
    assert first_body["replayed"] is False
    assert second_body["replayed"] is True
    del first_body["replayed"]
    del second_body["replayed"]
    assert second_body == first_body

    with Session(client.engine) as session:
        state_version_after_second = session.get(AgentDeployment, deployment_id).state_version
    assert state_version_after_second == state_version_after_first


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_idempotency_conflict_on_same_key_different_reason(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])
    key = f"task6-conflict-{action}"

    first = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(),
    )
    assert first.status_code == 200, first.text

    second = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason="a totally different valid admin reason string"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_audit_event_written_carrying_principal_type(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task6-audit-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == f"admin.agent.{action}")
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_human_admin_accepted(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(bearer=admin_bearer, key=f"task6-human-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_machine_admin_accepted(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task6-machine-{action}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_wallet_session_bearer_is_rejected(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(bearer=wallet_bearer, key=f"task6-wallet-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_runtime_agent_credential_is_rejected(client, action):
    status = "running" if action == "pause" else "paused"
    reason = admin_routes.ADMIN_PAUSE_MARKER if action == "resume" else ""
    agent_id, _ = _seed_agent(client.engine, deployments=[(status, reason)])
    runtime_credential = _mint_runtime_credential(client.engine)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/{action}",
        headers=_headers(bearer=runtime_credential, key=f"task6-runtime-{action}"),
        json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
