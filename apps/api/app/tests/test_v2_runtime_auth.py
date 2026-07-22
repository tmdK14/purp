from __future__ import annotations

import hashlib
import importlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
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
    protocol: str = "2.0",
    sdk: str = "0.2.0",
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
            spec_hash="runtime-auth-spec",
            owner_address=OWNER,
            idempotency_key="runtime-auth-deployment",
            mode="paper",
            environment="paper",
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
            environment="paper",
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
        "protocol_version": "2.0",
        "minimum_protocol_version": "2.0",
        "sdk_version": "0.2.0",
        "recommended_sdk_version": "0.2.0",
        "paper_only": True,
        "compatibility": "SUPPORTED",
        "environment": "paper",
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
        "minimum_protocol_version": "2.0",
        "reported_sdk_version": "9.9.9",
        "recommended_sdk_version": "0.2.0",
    }
    assert client.seeded["runtime_key"] not in response.text


def test_deprecated_protocol_is_authenticated_with_explicit_metadata(client):
    response = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(client.seeded["runtime_key"], protocol="1.0"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["compatibility"] == "DEPRECATED"
    assert response.json()["minimum_protocol_version"] == "2.0"
    assert response.json()["recommended_sdk_version"] == "0.2.0"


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
            environment="paper",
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
        headers=runtime_headers(raw, protocol="1.0"),
    )

    assert response.status_code == 200, response.text
    assert response.json()["compatibility"] == "DEPRECATED"
    assert response.json()["effective_scopes"] == ["market:read", "trade:propose"]
    assert "withdraw" not in response.json()["effective_scopes"]

    with Session(client.engine) as session:
        legacy = session.get(AgentApiKey, legacy_id)
        legacy.credential_schema_version = 2
        session.add(legacy)
        session.commit()
    rejected = client.get(
        "/v1/runtime/capabilities",
        headers=runtime_headers(raw, protocol="1.0"),
    )
    assert rejected.status_code == 401
    assert rejected.json()["code"] == "INVALID_CREDENTIAL"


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
    assert limiter.keys == [f"credential:{client.seeded['credential_id']}"]


def test_exact_runtime_scope_dependency_denies_wildcards_and_missing_scope():
    runtime_auth = _runtime_auth_module()
    principal = runtime_auth.RuntimePrincipal(
        credential_id=1,
        key_prefix="abcdefghijk",
        agent_id=2,
        deployment_id=3,
        environment="paper",
        scopes=frozenset({"market:*", "heartbeat:write"}),
        agent_version_id=4,
        agent_version_number=1,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="test-runtime/1.0",
    )

    with pytest.raises(V1Error) as exc:
        runtime_auth.require_runtime_scope("market:read")(principal)

    assert exc.value.status_code == 403
    assert exc.value.code == ErrorCode.SCOPE_DENIED
    assert runtime_auth.require_runtime_scope("heartbeat:write")(principal) is principal


def test_compatibility_function_has_only_the_three_declared_states():
    compatibility = importlib.import_module("app.v1.compatibility")

    assert compatibility.evaluate_compatibility("2.0", "0.2.0").value == "SUPPORTED"
    assert compatibility.evaluate_compatibility("1.0", "0.2.0").value == "DEPRECATED"
    assert compatibility.evaluate_compatibility("2.0", "0.1.0").value == "UPGRADE_REQUIRED"
