from __future__ import annotations

import hashlib
import importlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent, UserSession
from app.services.auth import _hash
from app.v1.credentials import PepperRegistry, generate_agent_key
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import AgentApiKey, AgentVersion, User


OWNER = "0x" + "d" * 40
WALLET_TOKEN = "v2-runtime-wallet-token"


def _runtime_auth_module():
    try:
        return importlib.import_module("app.v1.runtime_auth")
    except ModuleNotFoundError:
        pytest.fail("runtime authentication dependency is not implemented")


def runtime_headers(
    credential: str,
    *,
    protocol: str = "3.0",
    sdk: str = "0.3.0",
    runtime: str = "test-runtime/1.0",
    agent_version: str = "1",
) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": protocol,
        "X-Purp-SDK-Version": sdk,
        "X-Purp-Runtime-Version": runtime,
        "X-Purp-Agent-Version": agent_version,
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "runtime-auth-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 5)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_token", "runtime-admin-token")

    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Runtime Auth Cat",
            slug="runtime-auth-cat",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=datetime.now(timezone.utc),
        )
        session.add(version)
        session.flush()
        agent.current_version_id = version.id
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="runtime-auth-spec",
            owner_address=OWNER,
            idempotency_key="runtime-auth-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all(
            [
                agent,
                deployment,
                UserSession(
                    address=OWNER,
                    token_hash=_hash(WALLET_TOKEN),
                    scopes="account:read,account:trade",
                    expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                ),
            ]
        )
        session.commit()
        session.refresh(agent)
        session.refresh(version)
        session.refresh(deployment)

        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=["market:read", "heartbeat:write"],
            environment="restricted_live",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        seeded = {
            "agent_id": agent.id,
            "version_id": version.id,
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
    yield value
    app.dependency_overrides.clear()


def test_wallet_and_admin_principals_are_rejected_on_runtime_route(client):
    wallet = client.get("/v1/runtime/capabilities", headers=runtime_headers(WALLET_TOKEN))
    wallet_without_claims = client.get(
        "/v1/runtime/capabilities",
        headers={"Authorization": f"Bearer {WALLET_TOKEN}"},
    )
    admin = client.get(
        "/v1/runtime/capabilities", headers={"X-Admin-Token": "runtime-admin-token"}
    )

    assert wallet.status_code == 401
    assert wallet.json()["code"] == "INVALID_CREDENTIAL"
    assert wallet_without_claims.status_code == 401
    assert wallet_without_claims.json()["code"] == "INVALID_CREDENTIAL"
    assert admin.status_code == 401
    assert admin.json()["code"] == "RUNTIME_AUTH_REQUIRED"


def test_unauthenticated_runtime_requests_are_rate_limited_before_credential_lookup(
    client, monkeypatch
):
    """Failed authentication must cost the caller a budget, not just the database."""
    import app.main as main_module
    from app.v1 import runtime_auth

    # Pin the limiter clock so the fixed window cannot roll over mid-test, and
    # shrink the budget so the assertion does not depend on issuing hundreds of
    # requests. Both make this deterministic under a full-suite run.
    monkeypatch.setattr(main_module.runtime_rate_limiter, "_clock", lambda: 1000.0)
    monkeypatch.setattr(runtime_auth, "PREAUTH_RATE_LIMIT", 5)

    statuses = [
        client.get(
            "/v1/runtime/capabilities",
            headers=runtime_headers(f"purp_live_bogus{index:05d}_padding"),
        ).status_code
        for index in range(8)
    ]

    assert statuses[0] == 401
    assert 429 in statuses, "unauthenticated runtime traffic was never throttled"
    assert statuses[-1] == 429


def test_preauth_budget_is_per_forwarded_client_not_per_proxy(client, monkeypatch):
    """Behind a proxy every caller shares request.client.host.

    Keying on it would collapse the per-IP budget into one global ceiling, so
    one abusive client would 429 every legitimate runtime.
    """
    import app.main as main_module
    from app.v1 import runtime_auth

    monkeypatch.setattr(main_module.runtime_rate_limiter, "_clock", lambda: 2000.0)
    monkeypatch.setattr(runtime_auth, "PREAUTH_RATE_LIMIT", 3)

    noisy = [
        client.get(
            "/v1/runtime/capabilities",
            headers={
                **runtime_headers(f"purp_live_noisy{index:05d}_pad"),
                "X-Forwarded-For": "198.51.100.7",
            },
        ).status_code
        for index in range(5)
    ]
    quiet = client.get(
        "/v1/runtime/capabilities",
        headers={
            **runtime_headers(client.seeded["runtime_key"]),
            "X-Forwarded-For": "203.0.113.9",
        },
    )

    assert 429 in noisy, "the noisy forwarded client was never throttled"
    assert quiet.status_code == 200, "a quiet client behind the same proxy was penalised"


def test_preauth_limit_does_not_consume_the_authenticated_credential_budget(client):
    """A valid credential must keep its own full per-credential budget."""
    from app.v1.runtime_auth import RUNTIME_RATE_LIMIT

    for index in range(20):
        client.get(
            "/v1/runtime/capabilities",
            headers=runtime_headers(f"purp_live_bogus{index:05d}_padding"),
        )

    ok = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )

    assert ok.status_code == 200, ok.text
    assert RUNTIME_RATE_LIMIT == 120


def test_runtime_key_is_rejected_by_wallet_management_dependency(client):
    response = client.get(
        f"/v1/agents/{client.seeded['agent_id']}",
        headers={"Authorization": f"Bearer {client.seeded['runtime_key']}"},
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "invalid or expired session"


def test_authenticated_capabilities_are_server_derived_and_supported(client):
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "protocol_version": "3.0",
        "minimum_protocol_version": "3.0",
        "sdk_version": "0.3.0",
        "recommended_sdk_version": "0.3.0",
        "paper_only": True,
        "compatibility": "SUPPORTED",
        "environment": "restricted_live",
        "allowed_scopes": [
            "credits:read",
            "credits:use",
            "decision:write",
            "heartbeat:write",
            "logs:write",
            "market:read",
            "positions:read",
            "risk:read",
            "trade:propose",
            "vault:read",
        ],
        "forbidden_scopes": [
            "fee:update",
            "key:create",
            "key:rotate",
            "owner:update",
            "risk:increase",
            "transfer",
            "vault:admin",
            "withdraw",
        ],
        "effective_scopes": ["heartbeat:write", "market:read"],
        "execution_enabled": False,
        "readiness_live_intents_enabled": False,
    }


def test_agent_version_claim_cannot_change_attribution(client):
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"], agent_version="2"),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "AGENT_VERSION_MISMATCH"
    assert response.json()["details"] == {
        "reported_agent_version": 2,
        "expected_agent_version": 1,
    }


def test_paused_deployment_keeps_heartbeat_diagnostics_but_denies_runtime_reads(client):
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        assert deployment is not None
        deployment.status = "paused"
        session.add(deployment)
        session.commit()

    capabilities = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )
    context = client.get(
        "/v1/runtime/context",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )

    assert capabilities.status_code == 200
    assert context.status_code == 409
    assert context.json()["code"] == "DEPLOYMENT_UNAVAILABLE"
    assert "paused" in context.json()["message"].lower()


@pytest.mark.parametrize(
    "header",
    [
        "X-Purp-Protocol-Version",
        "X-Purp-SDK-Version",
        "X-Purp-Runtime-Version",
        "X-Purp-Agent-Version",
    ],
)
def test_all_runtime_version_headers_are_required_before_handler(client, header):
    headers = runtime_headers(client.seeded["runtime_key"])
    headers.pop(header)

    response = client.get("/v1/runtime/capabilities", headers=headers)

    assert response.status_code == 426
    assert response.json()["code"] == "UPGRADE_REQUIRED"
    assert set(response.json()) == {"code", "message", "request_id", "details"}


def test_unsupported_protocol_or_sdk_returns_bounded_upgrade_metadata(client):
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(
            client.seeded["runtime_key"], protocol="9.9", sdk="9.9.9"
        ),
    )

    assert response.status_code == 426
    assert response.json()["code"] == "UPGRADE_REQUIRED"
    assert response.json()["details"] == {
        "reported_protocol_version": "9.9",
        "minimum_protocol_version": "3.0",
        "reported_sdk_version": "9.9.9",
        "recommended_sdk_version": "0.3.0",
    }
    assert client.seeded["runtime_key"] not in response.text


def test_prior_protocol_is_rejected_with_actionable_upgrade_metadata(client):
    """Phase 3 froze the protocol at 3.0; the former 1.0/2.0 protocols upgrade."""
    for prior in ("1.0", "2.0"):
        response = client.get(
            "/v1/runtime/capabilities",
            headers=runtime_headers(client.seeded["runtime_key"], protocol=prior),
        )

        assert response.status_code == 426, response.text
        assert response.json()["code"] == "UPGRADE_REQUIRED"
        assert response.json()["details"]["minimum_protocol_version"] == "3.0"
        assert response.json()["details"]["recommended_sdk_version"] == "0.3.0"
        assert "0.3.0" in response.json()["message"]


@pytest.mark.parametrize(
    ("protocol", "sdk"),
    [
        ("1.0", "9.9.9"),
        ("2.0", "0.1.0"),
        ("9.9", "0.2.0"),
    ],
)
def test_compatibility_requires_an_allowed_protocol_and_sdk_pair(
    client, protocol, sdk
):
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(
            client.seeded["runtime_key"], protocol=protocol, sdk=sdk
        ),
    )

    assert response.status_code == 426
    assert response.json()["code"] == "UPGRADE_REQUIRED"


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("revoked", "CREDENTIAL_REVOKED"),
        ("expired", "CREDENTIAL_EXPIRED"),
        ("environment", "ENVIRONMENT_DENIED"),
        ("terminal", "DEPLOYMENT_UNAVAILABLE"),
        ("binding", "DEPLOYMENT_UNAVAILABLE"),
    ],
)
def test_runtime_auth_rechecks_durable_credential_and_deployment_state(
    client, mutation, expected_code
):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        if mutation == "revoked":
            credential.revoked_at = datetime.now(timezone.utc)
        elif mutation == "expired":
            credential.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        elif mutation == "environment":
            deployment.environment = "shadow"
        elif mutation == "terminal":
            deployment.status = "stopped"
        else:
            deployment.agent_id = credential.agent_id + 1000
        session.add(credential)
        session.add(deployment)
        session.commit()

    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )

    assert response.status_code in {401, 409}
    assert response.json()["code"] == expected_code


def test_wrong_secret_and_non_fixed_v2_syntax_are_invalid(client):
    valid = client.seeded["runtime_key"]
    wrong_secret = valid[:-1] + ("A" if valid[-1] != "A" else "B")
    malformed = valid.replace("purp_test_", "purp_test_extra_", 1)

    for candidate in (wrong_secret, malformed, WALLET_TOKEN):
        response = client.get(
            "/v1/runtime/capabilities", headers=runtime_headers(candidate)
        )
        assert response.status_code == 401
        assert response.json()["code"] == "INVALID_CREDENTIAL"
        assert candidate not in response.text


def test_legacy_locator_is_metadata_driven_and_scopes_only_narrow(client):
    raw = "purp_deadbeef." + "L" * 43
    with Session(client.engine) as session:
        legacy = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            key_prefix="purp_deadbeef",
            key_hash=hashlib.sha256(raw.encode()).hexdigest(),
            scopes=["runtime:read", "runtime:intents:write"],
            environment="restricted_live",
            digest_algorithm="sha256_legacy",
            pepper_version=None,
            credential_schema_version=1,
            legacy_scope_version=1,
        )
        session.add(legacy)
        session.commit()
        session.refresh(legacy)
        legacy_id = legacy.id

    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw),
    )

    assert response.status_code == 200, response.text
    assert response.json()["compatibility"] == "SUPPORTED"
    assert response.json()["effective_scopes"] == ["market:read", "trade:propose"]
    assert "withdraw" not in response.json()["effective_scopes"]

    with Session(client.engine) as session:
        legacy = session.get(AgentApiKey, legacy_id)
        legacy.credential_schema_version = 2
        session.add(legacy)
        session.commit()
    rejected = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw),
    )
    assert rejected.status_code == 401
    assert rejected.json()["code"] == "INVALID_CREDENTIAL"


def test_missing_current_pepper_fails_closed_even_for_legacy_runtime_auth(client, monkeypatch):
    raw = "purp_abcd1234." + "L" * 43
    with Session(client.engine) as session:
        session.add(
            AgentApiKey(
                agent_id=client.seeded["agent_id"],
                deployment_id=client.seeded["deployment_id"],
                key_prefix="purp_abcd1234",
                key_hash=hashlib.sha256(raw.encode()).hexdigest(),
                scopes=["runtime:read"],
                environment="restricted_live",
                digest_algorithm="sha256_legacy",
                pepper_version=None,
                credential_schema_version=1,
                legacy_scope_version=1,
            )
        )
        session.commit()
    monkeypatch.setattr(settings, "agent_key_pepper", "")

    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw),
    )

    assert response.status_code == 503
    assert response.json()["code"] == "INVALID_CREDENTIAL"
    assert "pepper" in response.json()["message"].lower()


def test_bound_legacy_deployment_lookup_is_eligible_and_limited_to_two(client):
    raw = "purp_feedface." + "L" * 43
    with Session(client.engine) as session:
        legacy = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            key_prefix="purp_feedface",
            key_hash=hashlib.sha256(raw.encode()).hexdigest(),
            scopes=["runtime:read"],
            environment="restricted_live",
            digest_algorithm="sha256_legacy",
            pepper_version=None,
            credential_schema_version=1,
            legacy_scope_version=1,
        )
        session.add(legacy)
        session.commit()

    deployment_queries: list[tuple[str, object]] = []

    def capture_deployment_query(
        _connection, _cursor, statement, parameters, _context, _executemany
    ):
        if "from agent_deployments" in statement.lower():
            deployment_queries.append((statement.lower(), parameters))

    event.listen(client.engine, "before_cursor_execute", capture_deployment_query)
    try:
        response = client.get(
            "/v1/runtime/capabilities",
            headers=runtime_headers(raw),
        )
    finally:
        event.remove(client.engine, "before_cursor_execute", capture_deployment_query)

    assert response.status_code == 200, response.text
    assert len(deployment_queries) == 1
    statement, parameters = deployment_queries[0]
    assert "agent_deployments.agent_id =" in statement
    assert "agent_deployments.environment =" in statement
    assert "agent_deployments.status not in" not in statement
    assert "agent_deployments.agent_version_id is not null" in statement
    assert " limit " in statement
    assert 2 in parameters


@pytest.mark.parametrize("terminal", ["stopped", "killed"])
def test_bound_legacy_terminal_deployment_revokes_all_active_keys(client, terminal):
    raw = "purp_fadefade." + "L" * 43
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = terminal
        legacy = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            key_prefix="purp_fadefade",
            key_hash=hashlib.sha256(raw.encode()).hexdigest(),
            scopes=["runtime:read"],
            environment="restricted_live",
            digest_algorithm="sha256_legacy",
            pepper_version=None,
            credential_schema_version=1,
            legacy_scope_version=1,
        )
        session.add_all([deployment, legacy])
        session.commit()
        session.refresh(legacy)
        legacy_id = legacy.id

    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "DEPLOYMENT_UNAVAILABLE"
    with Session(client.engine) as session:
        assert session.get(AgentApiKey, legacy_id).revoked_at is not None
        assert session.get(AgentApiKey, client.seeded["credential_id"]).revoked_at is not None


def test_last_used_write_is_throttled_to_configured_interval(client):
    first = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )
    assert first.status_code == 200
    with Session(client.engine) as session:
        after_first = session.get(AgentApiKey, client.seeded["credential_id"]).last_used_at
    assert after_first is not None

    second = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )
    assert second.status_code == 200
    with Session(client.engine) as session:
        after_second = session.get(AgentApiKey, client.seeded["credential_id"]).last_used_at
    assert after_second == after_first


def _detached_credential(client, last_used_at):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        credential.last_used_at = last_used_at
        session.add(credential)
        session.commit()
        session.refresh(credential)
        session.expunge(credential)
        return credential


def test_atomic_last_used_guard_allows_only_one_stale_snapshot_within_interval(client):
    runtime_auth = _runtime_auth_module()
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    first_snapshot = _detached_credential(client, base)
    second_snapshot = _detached_credential(client, base)

    with Session(client.engine) as session:
        runtime_auth._persist_last_used(
            session, first_snapshot, base + timedelta(seconds=301)
        )
    with Session(client.engine) as session:
        runtime_auth._persist_last_used(
            session, second_snapshot, base + timedelta(seconds=302)
        )

    with Session(client.engine) as session:
        persisted = session.get(
            AgentApiKey, client.seeded["credential_id"]
        ).last_used_at
    assert runtime_auth._as_utc(persisted) == base + timedelta(seconds=301)


def test_atomic_last_used_guard_never_moves_timestamp_backwards(client):
    runtime_auth = _runtime_auth_module()
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stale_snapshot = _detached_credential(client, base)
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        credential.last_used_at = base + timedelta(seconds=600)
        session.add(credential)
        session.commit()

    with Session(client.engine) as session:
        runtime_auth._persist_last_used(
            session, stale_snapshot, base + timedelta(seconds=301)
        )

    with Session(client.engine) as session:
        persisted = session.get(
            AgentApiKey, client.seeded["credential_id"]
        ).last_used_at
    assert runtime_auth._as_utc(persisted) == base + timedelta(seconds=600)


@pytest.mark.parametrize("dialect", [sqlite.dialect(), postgresql.dialect()])
def test_atomic_last_used_guard_compiles_for_sqlite_and_postgresql(dialect):
    runtime_auth = _runtime_auth_module()
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    assert hasattr(runtime_auth, "_last_used_update_statement"), (
        "atomic guarded last-used update statement is missing"
    )
    statement = runtime_auth._last_used_update_statement(7, now, 300)
    compiled = str(statement.compile(dialect=dialect)).lower()

    assert "update agent_api_keys" in compiled
    assert "last_used_at is null" in compiled
    assert "last_used_at <=" in compiled
    assert "agent_api_keys.id =" in compiled


def test_hot_limit_key_is_the_stored_credential_id(client):
    runtime_auth = _runtime_auth_module()

    class RecordingLimiter:
        def __init__(self):
            self.keys: list[str] = []

        def hit(self, key: str, *, limit: int, window_seconds: int) -> None:
            assert limit > 0
            assert window_seconds > 0
            self.keys.append(key)

    limiter = RecordingLimiter()
    app.dependency_overrides[runtime_auth.get_runtime_rate_limiter] = lambda: limiter
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"]),
    )

    assert response.status_code == 200, response.text
    credential_keys = [key for key in limiter.keys if key.startswith("credential:")]
    assert credential_keys == [f"credential:{client.seeded['credential_id']}"]
    # The coarse pre-auth budget is charged in addition to, never instead of,
    # the per-credential budget.
    assert any(key.startswith("preauth:") for key in limiter.keys)


def test_authenticated_rejections_are_credential_rate_limited(client):
    runtime_auth = _runtime_auth_module()

    class RecordingLimiter:
        def __init__(self):
            self.keys: list[str] = []

        def hit(self, key: str, *, limit: int, window_seconds: int) -> None:
            self.keys.append(key)

    limiter = RecordingLimiter()
    app.dependency_overrides[runtime_auth.get_runtime_rate_limiter] = lambda: limiter
    missing = runtime_headers(client.seeded["runtime_key"])
    missing.pop("X-Purp-SDK-Version")

    responses = [
        client.get("/v1/runtime/capabilities", headers=missing),
        client.get(
            "/v1/runtime/capabilities",
            headers=runtime_headers(client.seeded["runtime_key"], sdk="9.9.9"),
        ),
        client.get(
            "/v1/runtime/capabilities",
            headers=runtime_headers(client.seeded["runtime_key"], agent_version="2"),
        ),
    ]

    assert [response.status_code for response in responses] == [426, 426, 409]
    credential_keys = [key for key in limiter.keys if key.startswith("credential:")]
    assert credential_keys == [f"credential:{client.seeded['credential_id']}"] * 3
    assert len([key for key in limiter.keys if key.startswith("preauth:")]) == 3


def test_unbound_legacy_credential_fails_closed_across_deployment_turnover(client):
    raw = "purp_cafebabe." + "L" * 43
    with Session(client.engine) as session:
        legacy = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=None,
            key_prefix="purp_cafebabe",
            key_hash=hashlib.sha256(raw.encode()).hexdigest(),
            scopes=["runtime:read"],
            environment="restricted_live",
            digest_algorithm="sha256_legacy",
            pepper_version=None,
            credential_schema_version=1,
            legacy_scope_version=1,
        )
        session.add(legacy)
        session.commit()

    before_turnover = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw),
    )
    assert before_turnover.status_code == 409
    assert before_turnover.json()["code"] == "DEPLOYMENT_UNAVAILABLE"

    with Session(client.engine) as session:
        original = session.get(AgentDeployment, client.seeded["deployment_id"])
        original.status = "stopped"
        replacement = AgentDeployment(
            agent_id=client.seeded["agent_id"],
            route_version_id=None,
            agent_version_id=client.seeded["version_id"],
            spec_hash="runtime-auth-turnover-spec",
            owner_address=OWNER,
            idempotency_key="runtime-auth-turnover-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all([original, replacement])
        session.commit()

    after_turnover = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw),
    )
    assert after_turnover.status_code == 409
    assert after_turnover.json()["code"] == "DEPLOYMENT_UNAVAILABLE"


def test_current_locator_cannot_select_legacy_digest_verification(client):
    generated = generate_agent_key("paper", settings.pepper_registry)
    with Session(client.engine) as session:
        malformed_metadata = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            key_prefix=generated.prefix,
            key_hash=hashlib.sha256(generated.plaintext.encode()).hexdigest(),
            scopes=["runtime:read"],
            environment="restricted_live",
            digest_algorithm="sha256_legacy",
            pepper_version=None,
            credential_schema_version=1,
            legacy_scope_version=1,
        )
        session.add(malformed_metadata)
        session.commit()

    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(generated.plaintext),
    )

    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_CREDENTIAL"
    assert generated.plaintext not in response.text


def test_exact_runtime_scope_dependency_denies_wildcards_and_missing_scope():
    runtime_auth = _runtime_auth_module()
    principal = runtime_auth.RuntimePrincipal(
        credential_id=1,
        key_prefix="abcdefghijk",
        agent_id=2,
        deployment_id=3,
        environment="restricted_live",
        scopes=frozenset({"market:*", "heartbeat:write"}),
        agent_version_id=4,
        agent_version_number=1,
        protocol_version="3.0",
        sdk_version="0.3.0",
        runtime_version="test-runtime/1.0",
    )

    with pytest.raises(V1Error) as exc:
        runtime_auth.require_runtime_scope("market:read")(principal)

    assert exc.value.status_code == 403
    assert exc.value.code == ErrorCode.SCOPE_DENIED
    assert runtime_auth.require_runtime_scope("heartbeat:write")(principal) is principal


def test_compatibility_function_freezes_on_the_single_supported_pair():
    compatibility = importlib.import_module("app.v1.compatibility")

    # Phase 3 freeze: only protocol 3.0 with the 0.3.x SDK series is served.
    assert compatibility.evaluate_compatibility("3.0", "0.3.0").value == "SUPPORTED"
    assert compatibility.evaluate_compatibility("3.0", "0.3.4").value == "SUPPORTED"
    # The prior protocol and every other pair fail closed.
    assert compatibility.evaluate_compatibility("2.0", "0.2.0").value == "UPGRADE_REQUIRED"
    assert compatibility.evaluate_compatibility("1.0", "0.2.0").value == "UPGRADE_REQUIRED"
    assert compatibility.evaluate_compatibility("3.0", "0.2.0").value == "UPGRADE_REQUIRED"
    assert compatibility.evaluate_compatibility("3.0", "0.4.0").value == "UPGRADE_REQUIRED"
    # The DEPRECATED state stays declared for contract stability even though no
    # pair maps to it under the freeze.
    assert {status.value for status in compatibility.CompatibilityStatus} == {
        "SUPPORTED",
        "DEPRECATED",
        "UPGRADE_REQUIRED",
    }


def test_phase2_protocol_receives_exactly_upgrade_required(client):
    """Phase 3 freeze: protocol 2.0 clients must be told to upgrade, not served."""
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(
            client.seeded["runtime_key"], protocol="2.0", sdk="0.2.0"
        ),
    )

    assert response.status_code == 426
    body = response.json()
    assert body["code"] == "UPGRADE_REQUIRED"
    assert body["details"]["minimum_protocol_version"] == "3.0"
    assert body["details"]["recommended_sdk_version"] == "0.3.0"
