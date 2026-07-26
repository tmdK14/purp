from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, AuditEvent, StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1 import credentials as credential_module
from app.v1.credentials import (
    CANONICAL_RUNTIME_SCOPES,
    PepperRegistry,
    extract_candidate_prefix,
    generate_agent_key,
    issue_credential,
    list_credentials,
    normalize_runtime_scopes,
    parse_agent_key,
    revoke_credential,
    rotate_credential,
    verify_credential_digest,
)
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import AgentApiKey, AgentVersion, IdempotencyRecord, User


OWNER = "0x" + "c" * 40
TOKEN = "v2-credential-owner-token"


@pytest.fixture()
def registry() -> PepperRegistry:
    return PepperRegistry(current_version=7, secrets={6: b"old-pepper", 7: b"current-pepper"})


@pytest.fixture()
def engine():
    value = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(value)
    return value


def _seed_deployment(session: Session, *, status: str = "running", environment: str = "paper"):
    user = User(wallet_address=OWNER)
    session.add(user)
    session.flush()
    agent = StrategyAgent(
        owner_address=OWNER,
        owner_wallet_address=OWNER,
        owner_user_id=user.id,
        name="Credential Cat",
        slug="credential-cat",
    )
    session.add(agent)
    session.flush()
    version = AgentVersion(
        agent_id=agent.id,
        version_number=1,
        activated_at=datetime.now(timezone.utc),
    )
    session.add(version)
    session.flush()
    agent.current_version_id = version.id
    deployment = AgentDeployment(
        agent_id=agent.id,
        route_version_id=1,
        agent_version_id=version.id,
        spec_hash="credential-test-spec",
        owner_address=OWNER,
        idempotency_key=f"deployment-{status}-{environment}",
        mode=environment,
        environment=environment,
        status=status,
    )
    session.add(agent)
    session.add(deployment)
    session.commit()
    session.refresh(agent)
    session.refresh(deployment)
    return agent, version, deployment


@pytest.fixture()
def client(engine, monkeypatch):
    monkeypatch.setattr(settings, "agent_key_pepper", "route-current-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 9)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", '{"8":"route-old-pepper"}')
    with Session(engine) as session:
        session.add(
            UserSession(
                address=OWNER,
                token_hash=_hash(TOKEN),
                scopes="account:read,account:trade",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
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


def _headers(key: str = "credential-request-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}", "Idempotency-Key": key}


def test_generated_key_has_fixed_unambiguous_components(registry):
    issued = generate_agent_key("paper", registry)
    parsed = parse_agent_key(issued.plaintext)
    assert parsed.marker == "test"
    assert len(parsed.prefix) == 11
    assert len(parsed.secret) == 43
    assert issued.digest_algorithm == "HMAC_SHA256"
    assert issued.pepper_version == 7
    assert issued.credential_schema_version == 2

    live = parse_agent_key(generate_agent_key("restricted_live", registry).plaintext)
    assert live.marker == "live"
    with pytest.raises(V1Error) as exc:
        parse_agent_key(issued.plaintext + "_")
    assert exc.value.code == ErrorCode.INVALID_CREDENTIAL


def test_candidate_prefix_accepts_only_exact_current_or_phase1_locator(registry):
    current = generate_agent_key("shadow", registry)
    assert extract_candidate_prefix(current.plaintext) == current.prefix
    legacy = "purp_deadbeef." + "A" * 43
    assert extract_candidate_prefix(legacy) == "purp_deadbeef"
    for invalid in ("purp_deadbeef." + "A" * 42, "purp_test_short_" + "A" * 43):
        with pytest.raises(V1Error):
            extract_candidate_prefix(invalid)


def test_pepper_version_and_stored_metadata_choose_digest_verification(registry):
    issued = generate_agent_key("paper", registry)
    current = AgentApiKey(
        agent_id=1,
        deployment_id=1,
        key_prefix=issued.prefix,
        key_hash=issued.digest,
        scopes=["market:read"],
        environment="paper",
        digest_algorithm=issued.digest_algorithm,
        pepper_version=issued.pepper_version,
        credential_schema_version=issued.credential_schema_version,
    )
    assert verify_credential_digest(issued.plaintext, current, registry) is True
    assert verify_credential_digest(issued.plaintext + "x", current, registry) is False

    legacy_raw = "purp_deadbeef." + "B" * 43
    legacy = AgentApiKey(
        agent_id=1,
        key_prefix="purp_deadbeef",
        key_hash=hashlib.sha256(legacy_raw.encode()).hexdigest(),
        scopes=["runtime:read"],
        environment="paper",
        digest_algorithm="sha256_legacy",
        pepper_version=None,
        credential_schema_version=1,
        legacy_scope_version=1,
    )
    assert verify_credential_digest(legacy_raw, legacy, registry) is True
    legacy.credential_schema_version = 2
    assert verify_credential_digest(legacy_raw, legacy, registry) is False

    current.pepper_version = 99
    with pytest.raises(V1Error) as exc:
        verify_credential_digest(issued.plaintext, current, registry)
    assert exc.value.code == ErrorCode.INVALID_CREDENTIAL


def test_runtime_scopes_are_exact_deduplicated_and_legacy_maps_only_narrower():
    assert normalize_runtime_scopes(["market:read", "market:read", "heartbeat:write"]) == (
        "heartbeat:write",
        "market:read",
    )
    assert normalize_runtime_scopes(["runtime:read", "runtime:intents:write"], legacy_version=1) == (
        "market:read",
        "trade:propose",
    )
    assert "withdraw" not in CANONICAL_RUNTIME_SCOPES
    for scopes in (["withdraw"], ["runtime:read"], ["market:*"], []):
        with pytest.raises(V1Error) as exc:
            normalize_runtime_scopes(scopes)
        assert exc.value.code == ErrorCode.SCOPE_DENIED


def test_issue_list_rotate_and_revoke_are_metadata_safe_and_atomic(engine, registry):
    with Session(engine) as session:
        agent, _, deployment = _seed_deployment(session)
        expires_at = datetime.now(timezone.utc) + timedelta(days=30)
        issued = issue_credential(
            session,
            agent=agent,
            deployment=deployment,
            scopes=["trade:propose", "market:read"],
            expires_at=expires_at,
            actor_id=OWNER,
            idempotency_key="issue-lifecycle-1",
            registry=registry,
        )
        plaintext = issued.plaintext
        assert plaintext is not None
        assert issued.record.digest_algorithm == "HMAC_SHA256"
        assert issued.record.credential_schema_version == 2
        assert issued.record.deployment_id == deployment.id
        assert issued.record.scopes == ["market:read", "trade:propose"]

        rows = list_credentials(session, agent=agent)
        assert [row.id for row in rows] == [issued.record.id]
        assert "plaintext" not in rows[0].model_dump()

        claim = session.exec(select(IdempotencyRecord)).one()
        assert plaintext not in str(claim.model_dump())
        audit = session.exec(select(AuditEvent).where(AuditEvent.action == "api_key.create")).one()
        assert plaintext not in str(audit.model_dump())
        assert issued.record.key_hash not in str(audit.model_dump())

        with pytest.raises(V1Error) as replay:
            issue_credential(
                session,
                agent=agent,
                deployment=deployment,
                scopes=["market:read", "trade:propose"],
                expires_at=expires_at,
                actor_id=OWNER,
                idempotency_key="issue-lifecycle-1",
                registry=registry,
            )
        assert replay.value.code == ErrorCode.IDEMPOTENCY_REPLAY
        assert "already issued" in replay.value.message.lower()
        assert len(session.exec(select(AgentApiKey)).all()) == 1

        rotated = rotate_credential(
            session,
            agent=agent,
            deployment=deployment,
            old_key=issued.record,
            actor_id=OWNER,
            idempotency_key="rotate-lifecycle-1",
            registry=registry,
        )
        assert rotated.plaintext is not None and rotated.plaintext != plaintext
        assert issued.record.revoked_at is not None
        assert issued.record.replacement_key_id == rotated.record.id
        assert rotated.record.replaced_key_id == issued.record.id
        assert rotated.record.scopes == issued.record.scopes
        assert rotated.record.expires_at == issued.record.expires_at

        revoked = revoke_credential(session, agent=agent, key=rotated.record, actor_id=OWNER)
        assert revoked.revoked_at is not None
        assert revoke_credential(session, agent=agent, key=revoked, actor_id=OWNER).id == revoked.id


def test_concurrent_rotations_with_distinct_idempotency_keys_have_one_winner(
    tmp_path, monkeypatch, registry
):
    database = tmp_path / "credential-rotation-race.db"
    concurrent_engine = create_engine(
        f"sqlite:///{database.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    SQLModel.metadata.create_all(concurrent_engine)
    with Session(concurrent_engine) as session:
        agent, _, deployment = _seed_deployment(session)
        issued = issue_credential(
            session,
            agent=agent,
            deployment=deployment,
            scopes=["market:read"],
            expires_at=None,
            actor_id=OWNER,
            idempotency_key="race-source-create",
            registry=registry,
        )
        agent_id = agent.id
        deployment_id = deployment.id
        old_key_id = issued.record.id

    original_claim = credential_module.claim_idempotency
    claim_barrier = threading.Barrier(2)

    def synchronized_claim(*args, **kwargs):
        claim_barrier.wait(timeout=10)
        return original_claim(*args, **kwargs)

    generated_plaintexts: list[str] = []
    generated_lock = threading.Lock()
    original_generate = credential_module.generate_agent_key

    def tracked_generate(*args, **kwargs):
        generated = original_generate(*args, **kwargs)
        with generated_lock:
            generated_plaintexts.append(generated.plaintext)
        return generated

    monkeypatch.setattr(credential_module, "claim_idempotency", synchronized_claim)
    monkeypatch.setattr(credential_module, "generate_agent_key", tracked_generate)

    outcomes: dict[str, tuple[str, object]] = {}
    outcome_lock = threading.Lock()

    def rotate(idempotency_key: str) -> None:
        try:
            with Session(concurrent_engine) as session:
                result = rotate_credential(
                    session,
                    agent=session.get(StrategyAgent, agent_id),
                    deployment=session.get(AgentDeployment, deployment_id),
                    old_key=session.get(AgentApiKey, old_key_id),
                    actor_id=OWNER,
                    idempotency_key=idempotency_key,
                    registry=registry,
                )
            outcome = ("success", result.plaintext)
        except V1Error as error:
            outcome = (
                "error",
                {"code": error.code, "message": error.message, "details": error.details},
            )
        except Exception as error:  # pragma: no cover - assertion reports unexpected failures
            outcome = ("unexpected", repr(error))
        with outcome_lock:
            outcomes[idempotency_key] = outcome

    threads = [
        threading.Thread(target=rotate, args=("race-rotate-a",)),
        threading.Thread(target=rotate, args=("race-rotate-b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
        assert not thread.is_alive()

    successes = {key: value for key, value in outcomes.items() if value[0] == "success"}
    failures = {key: value for key, value in outcomes.items() if value[0] == "error"}
    assert len(successes) == 1, outcomes
    assert len(failures) == 1, outcomes
    losing_response = next(iter(failures.values()))[1]
    assert losing_response["code"] == ErrorCode.CREDENTIAL_REVOKED

    with Session(concurrent_engine) as session:
        old_key = session.get(AgentApiKey, old_key_id)
        replacements = list(
            session.exec(
                select(AgentApiKey).where(AgentApiKey.replaced_key_id == old_key_id)
            ).all()
        )
        assert len(replacements) == 1
        replacement = replacements[0]
        assert replacement.revoked_at is None
        assert old_key.revoked_at is not None
        assert old_key.replacement_key_id == replacement.id
        assert replacement.replaced_key_id == old_key.id

        rotation_claims = list(
            session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.endpoint == "credentials.rotate"
                )
            ).all()
        )
        assert len(rotation_claims) == 1
        assert rotation_claims[0].idempotency_key == next(iter(successes))
        rotation_audits = list(
            session.exec(
                select(AuditEvent).where(AuditEvent.action == "api_key.rotate")
            ).all()
        )
        assert len(rotation_audits) == 1

        durable_data = str(
            [row.model_dump() for row in replacements + rotation_claims + rotation_audits]
        )
        assert len(generated_plaintexts) == 2
        assert all(plaintext not in durable_data for plaintext in generated_plaintexts)
        assert all(plaintext not in str(losing_response) for plaintext in generated_plaintexts)


def test_canonical_routes_show_plaintext_once_and_listing_is_metadata_only(client):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session)
        agent_id, deployment_id = agent.id, deployment.id
    created = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=_headers("canonical-create-1"),
        json={"deployment_id": deployment_id, "scopes": ["market:read", "heartbeat:write"]},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["plaintext"].startswith("purp_test_")
    assert body["environment"] == "paper"
    assert body["last_used_at"] is None
    assert body["replacement_key_id"] is None
    assert body["replaced_key_id"] is None

    listing = client.get(f"/v1/agents/{agent_id}/keys", headers=_headers("list-unused-key"))
    assert listing.status_code == 200, listing.text
    assert "plaintext" not in listing.text.lower()
    assert body["key_prefix"] in listing.text

    replay = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=_headers("canonical-create-1"),
        json={"deployment_id": deployment_id, "scopes": ["heartbeat:write", "market:read"]},
    )
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert "plaintext" not in replay.text.lower()


def test_canonical_scope_and_authority_validation_precedes_key_generation(client):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session)
        agent_id, deployment_id = agent.id, deployment.id
    forbidden = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=_headers("forbidden-key-scope"),
        json={"deployment_id": deployment_id, "scopes": ["withdraw"]},
    )
    assert forbidden.status_code == 422, forbidden.text
    assert forbidden.json()["code"] == "SCOPE_DENIED"
    with Session(client.engine) as session:
        assert session.exec(select(AgentApiKey)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []

    authoritative = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=_headers("authoritative-field"),
        json={
            "deployment_id": deployment_id,
            "scopes": ["market:read"],
            "environment": "restricted_live",
            "agent_id": agent_id,
            "version_id": 999,
        },
    )
    assert authoritative.status_code == 422


@pytest.mark.parametrize("terminal", ["stopped", "killed", "failed"])
def test_terminal_deployments_cannot_receive_credentials(client, terminal):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session, status=terminal)
        agent_id, deployment_id = agent.id, deployment.id
    response = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=_headers(f"terminal-{terminal}"),
        json={"deployment_id": deployment_id, "scopes": ["market:read"]},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "DEPLOYMENT_UNAVAILABLE"


def test_canonical_rotation_tracks_lineage_and_never_replays_plaintext(client):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session)
        agent_id, deployment_id = agent.id, deployment.id
    created = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=_headers("rotate-source-create"),
        json={"deployment_id": deployment_id, "scopes": ["market:read"]},
    ).json()
    rotated = client.post(
        f"/v1/agents/{agent_id}/keys/{created['id']}/rotate",
        headers=_headers("canonical-rotate-1"),
    )
    assert rotated.status_code == 201, rotated.text
    replacement = rotated.json()
    assert replacement["replaced_key_id"] == created["id"]
    replay = client.post(
        f"/v1/agents/{agent_id}/keys/{created['id']}/rotate",
        headers=_headers("canonical-rotate-1"),
    )
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert "plaintext" not in replay.text.lower()

    revoked = client.post(
        f"/v1/agents/{agent_id}/keys/{replacement['id']}/revoke",
        headers=_headers("canonical-revoke-1"),
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_at"] is not None
    assert "plaintext" not in revoked.text.lower()


def test_deprecated_adapter_translates_scopes_and_advertises_narrowing(client):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session)
        agent_id, deployment_id = agent.id, deployment.id
    created = client.post(
        f"/v1/agents/{agent_id}/api-keys",
        headers=_headers("legacy-adapter-create"),
        json={
            "deployment_id": deployment_id,
            "environment": "paper",
            "scopes": ["runtime:read", "runtime:intents:write"],
        },
    )
    assert created.status_code == 201, created.text
    assert created.headers["Deprecation"] == "true"
    assert created.headers["Link"] == (
        f'</v1/agents/{agent_id}/keys>; rel="successor-version"'
    )
    assert created.headers["X-Purp-Legacy-Scope-Version"] == "1"
    assert created.json()["scopes"] == ["market:read", "trade:propose"]
    assert created.json()["plaintext"].startswith("purp_test_")
    with Session(client.engine) as session:
        stored = session.exec(select(AgentApiKey)).one()
        assert stored.credential_schema_version == 2
        assert stored.legacy_scope_version == 1

    mismatch = client.post(
        f"/v1/agents/{agent_id}/api-keys",
        headers=_headers("legacy-env-mismatch"),
        json={
            "deployment_id": deployment_id,
            "environment": "restricted_live",
            "scopes": ["runtime:read"],
        },
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "ENVIRONMENT_DENIED"


def test_metadata_only_phase1_credential_rotates_to_bound_v2_key(client):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session)
        legacy = AgentApiKey(
            agent_id=agent.id,
            deployment_id=None,
            key_prefix="purp_1234abcd",
            key_hash=hashlib.sha256(("purp_1234abcd." + "C" * 43).encode()).hexdigest(),
            scopes=["runtime:read", "runtime:heartbeat"],
            environment="paper",
            digest_algorithm="sha256_legacy",
            pepper_version=None,
            credential_schema_version=1,
            legacy_scope_version=1,
        )
        session.add(legacy)
        session.commit()
        session.refresh(legacy)
        agent_id, legacy_id, deployment_id = agent.id, legacy.id, deployment.id

    rotated = client.post(
        f"/v1/agents/{agent_id}/keys/{legacy_id}/rotate",
        headers=_headers("legacy-metadata-rotate"),
    )
    assert rotated.status_code == 201, rotated.text
    body = rotated.json()
    assert body["deployment_id"] == deployment_id
    assert body["scopes"] == ["heartbeat:write", "market:read"]
    assert body["plaintext"].startswith("purp_test_")
    with Session(client.engine) as session:
        old = session.get(AgentApiKey, legacy_id)
        replacement = session.get(AgentApiKey, body["id"])
        assert old.revoked_at is not None
        assert replacement.credential_schema_version == 2
        assert replacement.digest_algorithm == "HMAC_SHA256"


def test_deprecated_adapter_omitted_environment_is_server_derived(client):
    with Session(client.engine) as session:
        agent, _, deployment = _seed_deployment(session, environment="shadow")
        agent_id, deployment_id = agent.id, deployment.id
    created = client.post(
        f"/v1/agents/{agent_id}/api-keys",
        headers=_headers("legacy-shadow-derived"),
        json={"deployment_id": deployment_id, "scopes": ["runtime:read"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["environment"] == "shadow"
    assert created.json()["plaintext"].startswith("purp_test_")


def test_settings_builds_bounded_versioned_pepper_registry(monkeypatch):
    monkeypatch.setattr(settings, "agent_key_pepper", "new")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 4)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", '{"2":"oldest","3":"old"}')
    assert settings.pepper_registry.current_version == 4
    assert settings.pepper_registry.secrets == {2: b"oldest", 3: b"old", 4: b"new"}
