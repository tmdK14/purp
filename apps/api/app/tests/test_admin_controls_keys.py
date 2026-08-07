"""TDD coverage for admin controls 6-7 (Phase 6 WS2 Task 9): revoke one
runtime credential / revoke every runtime credential of an agent.

Both controls are IRREVERSIBLE. Revoke must block the exact real credential
from authenticating a runtime request; revoke-all must block EVERY prior key
belonging to the agent, report the count, and be idempotent (a fresh
revoke-all after everything is already revoked reports 0, not an error).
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
from app.v1.admin_credentials import mint_admin_session
from app.v1.credentials import generate_agent_key
from app.v1.models import AgentApiKey, AgentVersion, User

ADMIN_TOKEN = "task9-machine-admin-token"
WALLET = "0x" + "c" * 40
VALID_REASON = "operator confirmed this admin action is required"
PROTOCOL = "3.0"


def _runtime_headers(credential: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": PROTOCOL,
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "admin-key-tests/1.0",
        "X-Purp-Agent-Version": "1",
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "task9-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "task9-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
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


def _seed_agent_with_keys(engine, *, key_count: int = 1) -> dict:
    """Seed an agent with a running deployment and `key_count` live runtime
    credentials (scoped for the `/v1/runtime/heartbeat` route), returning the
    agent/deployment ids and the plaintext + row id of every minted key.
    """
    with Session(engine) as session:
        user = _get_or_create_user(session, WALLET)
        agent = StrategyAgent(
            owner_address=WALLET, owner_wallet_address=WALLET, owner_user_id=user.id,
            name="Task9 Agent", slug=f"task9-agent-{secrets.token_hex(4)}",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id, version_number=1,
            runtime_protocol_version=PROTOCOL, activated_at=datetime.now(timezone.utc),
        )
        session.add(version)
        session.flush()
        agent.current_version_id = version.id
        deployment = AgentDeployment(
            agent_id=agent.id, route_version_id=None, agent_version_id=version.id,
            spec_hash=f"task9-spec-{secrets.token_hex(4)}", owner_address=WALLET,
            idempotency_key=f"task9-deploy-{secrets.token_hex(4)}", mode="restricted_live",
            environment="restricted_live", status="running",
        )
        session.add_all([agent, deployment])
        session.flush()

        keys: list[dict] = []
        for _ in range(key_count):
            generated = generate_agent_key("paper", settings.pepper_registry)
            credential = AgentApiKey(
                agent_id=agent.id, deployment_id=deployment.id, key_prefix=generated.prefix,
                key_hash=generated.digest, scopes=["heartbeat:write"], environment="restricted_live",
                digest_algorithm=generated.digest_algorithm,
                pepper_version=generated.pepper_version,
                credential_schema_version=generated.credential_schema_version,
            )
            session.add(credential)
            session.flush()
            keys.append({"id": credential.id, "plaintext": generated.plaintext})

        session.commit()
        return {
            "agent_id": agent.id,
            "deployment_id": deployment.id,
            "keys": keys,
        }


def _seed_runtime_credential(engine) -> dict:
    """A separate agent/deployment/single-key seed for the shared-case
    runtime-credential-rejected test, mirroring `test_admin_controls_vaults.py`.
    """
    return _seed_agent_with_keys(engine, key_count=1)


def _heartbeat_attempt(client, credential: str, *, sequence: int = 1):
    return client.post(
        "/v1/runtime/heartbeat",
        headers=_runtime_headers(credential),
        json={
            "runtime_boot_id": "boot-000000000001",
            "sequence": sequence,
            "runtime_status": "healthy",
            "runtime_language": "python/3.14",
            "strategy_status": "evaluating",
            "uptime_seconds": 90,
            "metadata": {"worker": "one"},
        },
    )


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
# Control-specific: operational effect
# ---------------------------------------------------------------------------


def test_revoke_one_key_blocks_that_credential(client):
    seeded = _seed_agent_with_keys(client.engine, key_count=2)
    agent_id = seeded["agent_id"]
    target = seeded["keys"][0]
    other = seeded["keys"][1]

    # Sanity: both keys work before revocation.
    assert _heartbeat_attempt(client, target["plaintext"]).status_code == 200
    assert _heartbeat_attempt(client, other["plaintext"], sequence=2).status_code == 200

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/keys/{target['id']}/revoke",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-revoke-one"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["revoked_at"] is not None

    with Session(client.engine) as session:
        key = session.get(AgentApiKey, target["id"])
        assert key.revoked_at is not None

    revoked_attempt = _heartbeat_attempt(client, target["plaintext"], sequence=3)
    assert revoked_attempt.status_code == 401, revoked_attempt.text
    assert revoked_attempt.json()["code"] == "CREDENTIAL_REVOKED"

    # The other key is untouched.
    still_ok = _heartbeat_attempt(client, other["plaintext"], sequence=4)
    assert still_ok.status_code == 200, still_ok.text


def test_revoked_key_cannot_authenticate_runtime(client):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key = seeded["keys"][0]

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/keys/{key['id']}/revoke",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-revoke-runtime"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    revoked_attempt = _heartbeat_attempt(client, key["plaintext"])
    assert revoked_attempt.status_code == 401, revoked_attempt.text


def test_revoke_all_blocks_every_credential(client):
    seeded = _seed_agent_with_keys(client.engine, key_count=3)
    agent_id = seeded["agent_id"]
    keys = seeded["keys"]

    for index, key in enumerate(keys):
        assert _heartbeat_attempt(client, key["plaintext"], sequence=index + 1).status_code == 200

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/keys/revoke-all",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-revoke-all"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["revoked_key_count"] == 3
    assert sorted(body["revoked_key_ids"]) == sorted(key["id"] for key in keys)

    with Session(client.engine) as session:
        for key in keys:
            row = session.get(AgentApiKey, key["id"])
            assert row.revoked_at is not None

    for index, key in enumerate(keys):
        attempt = _heartbeat_attempt(client, key["plaintext"], sequence=100 + index)
        assert attempt.status_code == 401, attempt.text
        assert attempt.json()["code"] == "CREDENTIAL_REVOKED"


def test_revoke_all_reports_count_and_replay_returns_zero(client):
    seeded = _seed_agent_with_keys(client.engine, key_count=2)
    agent_id = seeded["agent_id"]

    first = client.post(
        f"/v1/admin/agents/{agent_id}/keys/revoke-all",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-revoke-all-count"),
        json=_body(),
    )
    assert first.status_code == 200, first.text
    assert first.json()["revoked_key_count"] == 2
    assert first.json()["replayed"] is False

    # Idempotent replay of the same idempotency key returns the stored result
    # without reapplying (count unchanged, replayed=True).
    replay = client.post(
        f"/v1/admin/agents/{agent_id}/keys/revoke-all",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-revoke-all-count"),
        json=_body(),
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["revoked_key_count"] == 2
    assert replay.json()["replayed"] is True

    # A fresh revoke-all (new idempotency key) after everything is already
    # revoked is not an error -- it reports 0.
    fresh = client.post(
        f"/v1/admin/agents/{agent_id}/keys/revoke-all",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-revoke-all-fresh"),
        json=_body(),
    )
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["revoked_key_count"] == 0
    assert fresh.json()["revoked_key_ids"] == []
    assert fresh.json()["replayed"] is False


# ---------------------------------------------------------------------------
# Atomicity: mutation + audit + idempotency completion must commit as ONE
# transaction (WS2 Task 5 guarantee). Simulate a crash after `apply()` has
# already performed the revocation(s) but before the framework's single
# commit, and assert everything -- the revocation(s) AND the `admin.key.
# revoke[_all]` audit event -- rolls back together (both-or-neither).
# ---------------------------------------------------------------------------


def test_revoke_one_crash_after_apply_rolls_back_atomically(client, monkeypatch):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]

    import app.v1.admin_controls as admin_controls_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated crash between apply() and commit")

    monkeypatch.setattr(admin_controls_module, "record_audit_event", boom)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-crash-one"),
        json=_body(),
    )
    assert resp.status_code == 500, resp.text

    with Session(client.engine) as session:
        key = session.get(AgentApiKey, key_id)
        assert key.revoked_at is None, "revocation must not survive an aborted commit"

        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.action.in_(["admin.key.revoke", "api_key.revoke"])
            )
        ).all()
        assert events == [], "no audit event may be persisted without the matching mutation"


def test_revoke_all_crash_after_apply_rolls_back_atomically(client, monkeypatch):
    seeded = _seed_agent_with_keys(client.engine, key_count=3)
    agent_id = seeded["agent_id"]
    keys = seeded["keys"]

    import app.v1.admin_controls as admin_controls_module

    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated crash between apply() and commit")

    monkeypatch.setattr(admin_controls_module, "record_audit_event", boom)

    resp = client.post(
        f"/v1/admin/agents/{agent_id}/keys/revoke-all",
        headers=_headers(admin_token=ADMIN_TOKEN, key="task9-crash-all"),
        json=_body(),
    )
    assert resp.status_code == 500, resp.text

    with Session(client.engine) as session:
        for key in keys:
            row = session.get(AgentApiKey, key["id"])
            assert row.revoked_at is None, "no key in the batch may be partially revoked"

        events = session.exec(
            select(AuditEvent).where(
                AuditEvent.action.in_(["admin.key.revoke_all", "api_key.revoke"])
            )
        ).all()
        assert events == [], "no audit event may be persisted without the matching mutations"


# ---------------------------------------------------------------------------
# Shared control cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_reason_validation_rejected(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )

    too_short = client.post(
        path,
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task9-reason-short-{scenario}"),
        json=_body(reason="short12"),
    )
    assert too_short.status_code == 422, too_short.text

    too_long = client.post(
        path,
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task9-reason-long-{scenario}"),
        json=_body(reason="x" * 501),
    )
    assert too_long.status_code == 422, too_long.text

    control_chars = client.post(
        path,
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task9-reason-ctrl-{scenario}"),
        json=_body(reason="bad\x00reason-with-enough-length"),
    )
    assert control_chars.status_code == 422, control_chars.text

    not_confirmed = client.post(
        path,
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task9-reason-confirm-{scenario}"),
        json=_body(confirm=False),
    )
    assert not_confirmed.status_code == 422, not_confirmed.text


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_idempotent_replay_returns_stored_result_without_reapplying(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )
    key = f"task9-replay-{scenario}"

    first = client.post(path, headers=_headers(admin_token=ADMIN_TOKEN, key=key), json=_body())
    assert first.status_code == 200, first.text

    second = client.post(path, headers=_headers(admin_token=ADMIN_TOKEN, key=key), json=_body())
    assert second.status_code == 200, second.text
    first_body = first.json()
    second_body = second.json()
    assert first_body["replayed"] is False
    assert second_body["replayed"] is True
    del first_body["replayed"]
    del second_body["replayed"]
    assert second_body == first_body


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_idempotency_conflict_on_same_key_different_reason(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )
    key = f"task9-conflict-{scenario}"

    first = client.post(path, headers=_headers(admin_token=ADMIN_TOKEN, key=key), json=_body())
    assert first.status_code == 200, first.text

    second = client.post(
        path,
        headers=_headers(admin_token=ADMIN_TOKEN, key=key),
        json=_body(reason="a totally different valid admin reason string"),
    )
    assert second.status_code == 409, second.text
    assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize(
    "scenario,expected_action",
    [("single", "admin.key.revoke"), ("all", "admin.key.revoke_all")],
)
def test_audit_event_written_carrying_principal_type(client, scenario, expected_action):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )

    resp = client.post(
        path,
        headers=_headers(admin_token=ADMIN_TOKEN, key=f"task9-audit-{scenario}"),
        json=_body(),
    )
    assert resp.status_code == 200, resp.text

    with Session(client.engine) as session:
        event = session.exec(
            select(AuditEvent).where(AuditEvent.action == expected_action)
        ).first()
        assert event is not None
        assert event.actor_type == "machine_admin"


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_human_admin_accepted(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )
    admin_bearer = _mint_admin_bearer(client.engine)

    resp = client.post(
        path, headers=_headers(bearer=admin_bearer, key=f"task9-human-{scenario}"), json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_machine_admin_accepted(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )

    resp = client.post(
        path, headers=_headers(admin_token=ADMIN_TOKEN, key=f"task9-machine-{scenario}"), json=_body(),
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_wallet_session_bearer_is_rejected(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )
    wallet_bearer = _mint_wallet_bearer(client.engine)

    resp = client.post(
        path, headers=_headers(bearer=wallet_bearer, key=f"task9-wallet-{scenario}"), json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text


@pytest.mark.parametrize("scenario", ["single", "all"])
def test_runtime_agent_credential_is_rejected(client, scenario):
    seeded = _seed_agent_with_keys(client.engine, key_count=1)
    agent_id = seeded["agent_id"]
    key_id = seeded["keys"][0]["id"]
    path = (
        f"/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"
        if scenario == "single"
        else f"/v1/admin/agents/{agent_id}/keys/revoke-all"
    )
    other_seed = _seed_runtime_credential(client.engine)
    runtime_credential = other_seed["keys"][0]["plaintext"]

    resp = client.post(
        path, headers=_headers(bearer=runtime_credential, key=f"task9-runtime-{scenario}"), json=_body(),
    )
    assert resp.status_code in (401, 403), resp.text
