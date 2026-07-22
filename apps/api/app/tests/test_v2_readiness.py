from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, Market, MarketSnapshot, StrategyAgent, UserSession, Venue
from app.services import queries
from app.services.auth import _hash
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    IdempotencyRecord,
    ReadinessResult,
    ReadinessRun,
    RuntimeEvent,
    TradeIntent,
    User,
    V1AgentDecision,
    Vault,
    VaultRiskLimits,
)


OWNER = "0x" + "9" * 40
STRANGER = "0x" + "a" * 40
OWNER_TOKEN = "task-nine-owner-token"
STRANGER_TOKEN = "task-nine-stranger-token"
RUNTIME_VERSION = "task-nine-runtime/1.0"
ALL_SCOPES = [
    "market:read",
    "vault:read",
    "positions:read",
    "risk:read",
    "trade:propose",
    "decision:write",
    "logs:write",
    "heartbeat:write",
]


def wallet_headers(token: str = OWNER_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def runtime_headers(credential: str, *, run_id: int | None = None, key: str | None = None):
    headers = {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "2.0",
        "X-Purp-SDK-Version": "0.2.0",
        "X-Purp-Runtime-Version": RUNTIME_VERSION,
        "X-Purp-Agent-Version": "1",
    }
    if run_id is not None:
        headers["X-Purp-Readiness-Run"] = str(run_id)
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "task-nine-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 9)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(settings, "runtime_protocol_supported", "2.0")
    monkeypatch.setattr(settings, "runtime_protocol_deprecated", "1.0")
    monkeypatch.setattr(settings, "runtime_sdk_supported", "0.2.0")
    monkeypatch.setattr(settings, "readiness_market", "BTC-PERP")
    monkeypatch.setattr(settings, "readiness_notional", Decimal("1"))
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Readiness Cat",
            slug="readiness-cat",
            status="paper",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="2.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Readiness Vault",
            base_asset="USDC",
            mode="paper",
            status="active",
            net_asset_value=Decimal("10000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("2"),
            max_order_notional=Decimal("100"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="task-nine-spec",
            owner_address=OWNER,
            idempotency_key="task-nine-deployment",
            mode="paper",
            environment="paper",
            status="running",
        )
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add_all([agent, limits, deployment, venue])
        session.flush()
        market = Market(
            venue_id=venue.id,
            symbol="BTC-PERP",
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add(market)
        session.flush()
        session.add(
            MarketSnapshot(
                market_id=market.id,
                timestamp=now - timedelta(seconds=5),
                mark_price=60000,
                volume_24h=100,
            )
        )
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=ALL_SCOPES,
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add_all(
            [
                credential,
                UserSession(
                    address=OWNER,
                    token_hash=_hash(OWNER_TOKEN),
                    scopes="account:read,account:trade",
                    expires_at=now + timedelta(hours=1),
                ),
                UserSession(
                    address=STRANGER,
                    token_hash=_hash(STRANGER_TOKEN),
                    scopes="account:read,account:trade",
                    expires_at=now + timedelta(hours=1),
                ),
            ]
        )
        session.commit()
        for record in (agent, version, vault, limits, deployment, credential):
            session.refresh(record)
        seeded = {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "credential": generated.plaintext,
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
    value.close()
    app.dependency_overrides.clear()


def start_run(client, key: str = "readiness-start-0001") -> dict:
    response = client.post(
        "/v1/runtime/readiness-runs",
        headers=runtime_headers(client.seeded["credential"], key=key),
        json={},
    )
    assert response.status_code == 201, response.text
    return response.json()


def exercise_required_evidence(client, run_id: int) -> None:
    base = runtime_headers(client.seeded["credential"], run_id=run_id)
    heartbeat = client.post(
        "/v1/runtime/heartbeat",
        headers=base,
        json={
            "runtime_boot_id": "task-nine-runtime-boot-0001",
            "sequence": 1,
            "runtime_status": "healthy",
            "runtime_language": "python",
            "strategy_status": "ready",
            "uptime_seconds": 1,
            "metadata": {},
        },
    )
    assert heartbeat.status_code == 200, heartbeat.text
    assert client.get("/v1/runtime/context", headers=base).status_code == 200
    assert client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&limit=1", headers=base
    ).status_code == 200
    assert client.get("/v1/runtime/risk-limits", headers=base).status_code == 200
    assert client.post(
        "/v1/runtime/decisions",
        headers=base | {"Idempotency-Key": "readiness-decision-0001"},
        json={"decision_type": "readiness", "summary": "endpoint evidence"},
    ).status_code == 201
    assert client.post(
        "/v1/runtime/logs",
        headers=base | {"Idempotency-Key": "readiness-logs-0001"},
        json={
            "batch_id": "readiness-log-batch-0001",
            "logs": [{"level": "info", "message": "ready", "metadata": {}}],
        },
    ).status_code == 201
    intent_headers = base | {"Idempotency-Key": "readiness-intent-0001"}
    intent_payload = {
        "client_intent_id": "readiness-client-intent-0001",
        "market": "BTC-PERP",
        "side": "buy",
        "requested_notional": "1",
    }
    first = client.post("/v1/runtime/trade-intents", headers=intent_headers, json=intent_payload)
    assert first.status_code == 201, first.text
    replay = client.post("/v1/runtime/trade-intents", headers=intent_headers, json=intent_payload)
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    invalid = client.get(
        "/v1/runtime/market-data?markets=NOT-APPROVED&limit=1", headers=base
    )
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "UNSUPPORTED_MARKET"


def finalize_run(client, run_id: int, key: str = "readiness-finalize-0001") -> dict:
    response = client.post(
        f"/v1/runtime/readiness-runs/{run_id}/finalize",
        headers=runtime_headers(client.seeded["credential"], key=key),
        json={},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_cli_cannot_submit_a_passing_result(client):
    run = start_run(client)
    forged = client.post(
        f"/v1/runtime/readiness-runs/{run['id']}/results",
        headers=runtime_headers(client.seeded["credential"]),
        json={"test_name": "heartbeat", "status": "passed"},
    )
    assert forged.status_code == 404


def test_real_endpoints_create_complete_immutable_server_attestation(client):
    run = start_run(client)
    exercise_required_evidence(client, run["id"])
    finalized = finalize_run(client, run["id"])

    assert finalized["historical_status"] == "passed"
    assert finalized["current_validity"] == "CURRENT"
    assert {item["test_name"] for item in finalized["results"]} == {
        "authentication",
        "heartbeat",
        "context",
        "market_data",
        "risk_limits",
        "decision_write",
        "log_write",
        "intent_schema",
        "invalid_market",
        "duplicate_idempotency",
    }
    assert all(item["status"] == "passed" for item in finalized["results"])
    assert next(item for item in finalized["results"] if item["test_name"] == "invalid_market")[
        "failure_code"
    ] == "UNSUPPORTED_MARKET"
    assert next(
        item for item in finalized["results"] if item["test_name"] == "duplicate_idempotency"
    )["failure_code"] == "IDEMPOTENCY_REPLAY"

    with Session(client.engine) as session:
        persisted = session.exec(
            select(ReadinessResult).where(ReadinessResult.readiness_run_id == run["id"])
        ).all()
        assert len(persisted) == 10
        for result in persisted:
            assert (
                result.deployment_id,
                result.agent_version_id,
                result.credential_id,
                result.protocol_version,
                result.sdk_version,
                result.runtime_version,
            ) == (
                client.seeded["deployment_id"],
                client.seeded["version_id"],
                client.seeded["credential_id"],
                "2.0",
                "0.2.0",
                RUNTIME_VERSION,
            )
            assert result.request_id
            assert result.referenced_resource_type
            assert result.referenced_resource_id
        intent = session.exec(select(TradeIntent)).one()
        assert intent.status == "cancelled"
        assert intent.processed_at is not None


def test_start_and_finalize_are_durable_idempotency_boundaries(client):
    run = start_run(client, "readiness-start-replay")
    replay = client.post(
        "/v1/runtime/readiness-runs",
        headers=runtime_headers(client.seeded["credential"], key="readiness-start-replay"),
        json={},
    )
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    finalized = finalize_run(client, run["id"], "readiness-finalize-replay")
    replay_finalize = client.post(
        f"/v1/runtime/readiness-runs/{run['id']}/finalize",
        headers=runtime_headers(
            client.seeded["credential"], key="readiness-finalize-replay"
        ),
        json={},
    )
    assert finalized["historical_status"] == "failed"
    assert replay_finalize.status_code == 409
    assert replay_finalize.json()["code"] == "IDEMPOTENCY_REPLAY"
    with Session(client.engine) as session:
        assert len(session.exec(select(ReadinessRun)).all()) == 1
        claims = session.exec(select(IdempotencyRecord)).all()
        assert {(claim.endpoint, claim.status) for claim in claims} == {
            ("runtime.readiness-runs.start", "completed"),
            ("runtime.readiness-runs.finalize", "completed"),
        }


def test_readiness_run_header_requires_exact_running_principal_ownership(client):
    run = start_run(client)
    with Session(client.engine) as session:
        record = session.get(ReadinessRun, run["id"])
        record.runtime_version = "some-other-runtime"
        session.add(record)
        session.commit()
    response = client.get(
        "/v1/runtime/context",
        headers=runtime_headers(client.seeded["credential"], run_id=run["id"]),
    )
    assert response.status_code == 409
    assert response.json()["code"] == "READINESS_RESTRICTED"
    write = client.post(
        "/v1/runtime/decisions",
        headers=runtime_headers(
            client.seeded["credential"],
            run_id=run["id"],
            key="foreign-readiness-must-not-write",
        ),
        json={"decision_type": "readiness", "summary": "must not persist"},
    )
    assert write.status_code == 409
    assert write.json()["code"] == "READINESS_RESTRICTED"
    with Session(client.engine) as session:
        assert [row.test_name for row in session.exec(select(ReadinessResult)).all()] == [
            "authentication"
        ]
        assert session.exec(select(V1AgentDecision)).all() == []


def test_readiness_is_paper_only(client):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        credential.environment = "restricted_live"
        deployment.environment = "restricted_live"
        deployment.mode = "restricted_live"
        session.add_all([credential, deployment])
        session.commit()
    response = client.post(
        "/v1/runtime/readiness-runs",
        headers=runtime_headers(client.seeded["credential"], key="readiness-live-denied"),
        json={},
    )
    assert response.status_code == 409
    assert response.json()["code"] == "READINESS_RESTRICTED"
    with Session(client.engine) as session:
        assert session.exec(select(ReadinessRun)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_owner_list_detail_and_history_are_owner_only(client):
    run = start_run(client)
    finalized = finalize_run(client, run["id"])
    listing = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/readiness-runs",
        headers=wallet_headers(),
    )
    detail = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/readiness-runs/{run['id']}",
        headers=wallet_headers(),
    )
    stranger = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/readiness-runs",
        headers=wallet_headers(STRANGER_TOKEN),
    )
    assert listing.status_code == detail.status_code == 200
    assert listing.json() == [detail.json()]
    assert detail.json()["historical_status"] == finalized["historical_status"]
    assert stranger.status_code == 404


def test_passed_history_becomes_stale_without_mutation(client):
    run = start_run(client)
    exercise_required_evidence(client, run["id"])
    finalized = finalize_run(client, run["id"])
    assert finalized["historical_status"] == "passed"

    with Session(client.engine) as session:
        stored = session.get(ReadinessRun, run["id"])
        original_completed = stored.completed_at
        original_status = stored.status
        limits = session.get(VaultRiskLimits, client.seeded["vault_id"])
        limits.allowed_markets = ["BTC-PERP", "ETH-PERP"]
        limits.max_leverage = Decimal("3")
        limits.updated_at = datetime.now(timezone.utc) + timedelta(seconds=1)
        session.add(limits)
        session.commit()
        session.refresh(stored)

        from app.v1.readiness import readiness_validity

        validity = readiness_validity(session, stored)
        assert validity.state == "STALE"
        assert validity.reasons
        assert stored.status == original_status == "passed"
        assert stored.completed_at == original_completed


@pytest.mark.parametrize(
    "mutation",
    ["version", "deployment", "credential", "protocol_policy", "sdk_policy"],
)
def test_current_validity_covers_every_authority_and_policy_change(client, monkeypatch, mutation):
    run = start_run(client)
    exercise_required_evidence(client, run["id"])
    finalize_run(client, run["id"])
    with Session(client.engine) as session:
        stored = session.get(ReadinessRun, run["id"])
        if mutation == "version":
            agent = session.get(StrategyAgent, client.seeded["agent_id"])
            replacement = AgentVersion(
                agent_id=agent.id,
                version_number=2,
                runtime_protocol_version="2.0",
                activated_at=datetime.now(timezone.utc),
            )
            session.add(replacement)
            session.flush()
            agent.current_version_id = replacement.id
            session.add(agent)
        elif mutation == "deployment":
            session.add(
                AgentDeployment(
                    agent_id=client.seeded["agent_id"],
                    route_version_id=None,
                    agent_version_id=client.seeded["version_id"],
                    spec_hash="replacement-spec",
                    owner_address=OWNER,
                    idempotency_key="replacement-deployment",
                    mode="paper",
                    environment="paper",
                    status="running",
                )
            )
        elif mutation == "credential":
            old = session.get(AgentApiKey, client.seeded["credential_id"])
            generated = generate_agent_key("paper", settings.pepper_registry)
            replacement = AgentApiKey(
                agent_id=old.agent_id,
                deployment_id=old.deployment_id,
                key_prefix=generated.prefix,
                key_hash=generated.digest,
                scopes=old.scopes,
                environment="paper",
                digest_algorithm=generated.digest_algorithm,
                pepper_version=generated.pepper_version,
                credential_schema_version=2,
                legacy_scope_version=1,
                replaced_key_id=old.id,
            )
            session.add(replacement)
            session.flush()
            old.replacement_key_id = replacement.id
            session.add(old)
        elif mutation == "protocol_policy":
            monkeypatch.setattr(settings, "runtime_protocol_supported", "3.0")
        else:
            monkeypatch.setattr(settings, "runtime_sdk_supported", "0.3.0")
        session.commit()

        from app.v1.readiness import readiness_validity

        assert readiness_validity(session, stored).state == "STALE"


def test_diagnostics_are_bounded_and_secret_redacted(client):
    run = start_run(client)
    with Session(client.engine) as session:
        from app.v1.readiness import attest_readiness_result
        from app.v1.runtime_auth import RuntimePrincipal

        principal = RuntimePrincipal(
            credential_id=client.seeded["credential_id"],
            key_prefix="abcdefghijk",
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            environment="paper",
            scopes=frozenset(ALL_SCOPES),
            agent_version_id=client.seeded["version_id"],
            agent_version_number=1,
            protocol_version="2.0",
            sdk_version="0.2.0",
            runtime_version=RUNTIME_VERSION,
        )
        attest_readiness_result(
            session,
            principal,
            run["id"],
            "context",
            request_id="request-bounded",
            referenced_resource_type="deployment",
            referenced_resource_id=str(client.seeded["deployment_id"]),
            diagnostic_details={
                "authorization": "Bearer secret-token",
                "oversized": "x" * 50_000,
            },
        )
        session.commit()
        result = session.exec(
            select(ReadinessResult).where(ReadinessResult.test_name == "context")
        ).one()
        rendered = str(result.diagnostic_details)
        assert "secret-token" not in rendered
        assert len(rendered) < 10_000
