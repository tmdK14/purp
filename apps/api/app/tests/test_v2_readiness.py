from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier, Event, Thread, current_thread

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex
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
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": RUNTIME_VERSION,
        "X-Purp-Agent-Version": "1",
    }
    if run_id is not None:
        headers["X-Purp-Readiness-Run"] = str(run_id)
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


@pytest.fixture()
def client(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'readiness.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "task-nine-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 9)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(settings, "runtime_protocol_supported", "3.0")
    monkeypatch.setattr(settings, "runtime_protocol_deprecated", "2.0")
    monkeypatch.setattr(settings, "runtime_sdk_supported", "0.3.0")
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
            runtime_protocol_version="3.0",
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


def runtime_principal(client):
    from app.v1.runtime_auth import RuntimePrincipal

    return RuntimePrincipal(
        credential_id=client.seeded["credential_id"],
        key_prefix="abcdefghijk",
        agent_id=client.seeded["agent_id"],
        deployment_id=client.seeded["deployment_id"],
        environment="paper",
        scopes=frozenset(ALL_SCOPES),
        agent_version_id=client.seeded["version_id"],
        agent_version_number=1,
        protocol_version="3.0",
        sdk_version="0.3.0",
        runtime_version=RUNTIME_VERSION,
    )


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
        "action": "open",
        "side": "long",
        "notional_usd": "1",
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
                "3.0",
                "0.3.0",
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


def test_public_intent_projection_excludes_readiness_evidence(client):
    """Readiness intents are structural paper probes and must never be public.

    Phase 2 ships no public trade-intent projection, so this proves the shared
    base statement itself excludes readiness rows. Any future projection built
    on it inherits the exclusion; one built without it will fail this test's
    sibling guard below.
    """
    from app.v1.models import TradeIntent
    from app.v1.runtime_telemetry import public_trade_intents_statement

    with Session(client.engine) as session:
        common = {
            "agent_id": client.seeded["agent_id"],
            "agent_version_id": client.seeded["version_id"],
            "deployment_id": client.seeded["deployment_id"],
            "vault_id": client.seeded["vault_id"],
            "market": "BTC-PERP",
            "side": "long",
        }
        session.add_all(
            [
                TradeIntent(
                    **common,
                    client_intent_id="readiness-probe",
                    idempotency_key="readiness-probe-key",
                    is_readiness_test=True,
                ),
                TradeIntent(
                    **common,
                    client_intent_id="genuine-intent",
                    idempotency_key="genuine-intent-key",
                    is_readiness_test=False,
                ),
            ]
        )
        session.commit()

        public = session.exec(public_trade_intents_statement()).all()

        assert len(public) == 1
        assert public[0].is_readiness_test is False


def test_every_trade_intent_query_is_scoped_or_explicitly_allowlisted(client):
    """Guard: a new select(TradeIntent) must not silently become a public view.

    Phase 2 ships no public trade-intent projection. This walks the whole v1
    and api surface so that adding one without the readiness exclusion fails
    here rather than leaking structural paper probes into public data.
    """
    import ast
    from pathlib import Path

    # Functions known to query TradeIntent for runtime-internal purposes. These
    # are not public projections; a reviewer must consciously extend this list.
    allowlist = {
        "public_trade_intents_statement",  # carries the exclusion itself
        "cleanup_readiness_intents",       # operates on readiness rows by design
        # Idempotency/conflict lookups scoped to the caller's own deployment.
        # These MUST see readiness rows: a readiness intent still has to collide
        # with a replayed key, which is exactly what the duplicate_idempotency
        # attestation proves. They are not projections and expose nothing.
        "_client_intent_conflict",
        "_deployment_key_conflict",
    }
    roots = [Path(__file__).resolve().parents[1] / name for name in ("v1", "api")]

    def queries_trade_intent(node: ast.AST) -> bool:
        """True if the node's body forms a TradeIntent query in any shape.

        Catches select(TradeIntent), the column form select(TradeIntent.id),
        and join(TradeIntent...) -- not just the bare-model literal, which a
        substring check would miss.
        """
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            func = inner.func
            is_select = isinstance(func, ast.Name) and func.id == "select"
            is_join = isinstance(func, ast.Attribute) and func.attr in {"join", "outerjoin"}
            if not (is_select or is_join):
                continue
            for arg in inner.args:
                target = arg
                while isinstance(target, ast.Attribute):
                    target = target.value
                if isinstance(target, ast.Name) and target.id == "TradeIntent":
                    return True
        return False

    offenders: list[str] = []
    for root in roots:
        for source_file in root.rglob("*.py"):
            tree = ast.parse(source_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if node.name in allowlist:
                    continue
                if queries_trade_intent(node) and "is_readiness_test" not in ast.unparse(node):
                    offenders.append(f"{source_file.name}:{node.name}")

    assert offenders == [], (
        "these query TradeIntent without excluding readiness rows; if one is a "
        f"public projection it leaks structural paper probes: {offenders}"
    )

    # And the shared helper still carries the exclusion it exists to provide.
    telemetry = Path(__file__).resolve().parents[1] / "v1" / "runtime_telemetry.py"
    helper = next(
        node
        for node in ast.walk(ast.parse(telemetry.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef)
        and node.name == "public_trade_intents_statement"
    )
    assert "is_readiness_test" in ast.unparse(helper)


def test_paused_deployment_denies_readiness_start_and_finalize(client):
    """Readiness writes durable evidence, so pause must deny it like other writes."""
    run = start_run(client, key="readiness-before-pause")

    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = "paused"
        session.add(deployment)
        session.commit()

    start_while_paused = client.post(
        "/v1/runtime/readiness-runs",
        headers=runtime_headers(client.seeded["credential"], key="readiness-start-paused"),
        json={},
    )
    finalize_while_paused = client.post(
        f"/v1/runtime/readiness-runs/{run['id']}/finalize",
        headers=runtime_headers(client.seeded["credential"], key="readiness-finalize-paused"),
        json={},
    )

    assert start_while_paused.status_code == 409
    assert start_while_paused.json()["code"] == "DEPLOYMENT_UNAVAILABLE"
    assert finalize_while_paused.status_code == 409
    assert finalize_while_paused.json()["code"] == "DEPLOYMENT_UNAVAILABLE"

    # No durable evidence may be written while paused: only the pre-pause run.
    with Session(client.engine) as session:
        assert [stored.id for stored in session.exec(select(ReadinessRun)).all()] == [run["id"]]

    # Heartbeat stays available so a paused runtime can still report health.
    heartbeat = client.post(
        "/v1/runtime/heartbeat",
        headers=runtime_headers(client.seeded["credential"], key="heartbeat-paused"),
        json={
            "runtime_boot_id": "boot-000000000042",
            "sequence": 1,
            "runtime_status": "healthy",
            "runtime_language": "python/3.14",
            "strategy_status": "evaluating",
            "uptime_seconds": 5,
            "metadata": {},
        },
    )
    assert heartbeat.status_code in {200, 201}, heartbeat.text


def test_paused_heartbeat_reports_health_but_writes_no_readiness_evidence(client):
    """A paused heartbeat carrying a readiness run must not create evidence.

    Heartbeat is exempt from the pause gate so a paused runtime can still
    report health. But the readiness attestation is durable evidence, and the
    pause invariant forbids writing it while paused -- even down this route.
    """
    run = start_run(client, key="paused-hb-run")

    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = "paused"
        session.add(deployment)
        session.commit()

    def readiness_results() -> list[str]:
        with Session(client.engine) as session:
            return [
                row.test_name
                for row in session.exec(
                    select(ReadinessResult).where(
                        ReadinessResult.readiness_run_id == run["id"]
                    )
                ).all()
            ]

    def readiness_events() -> list[str]:
        with Session(client.engine) as session:
            return [
                row.event_type
                for row in session.exec(
                    select(RuntimeEvent).where(
                        RuntimeEvent.readiness_run_id == run["id"]
                    )
                ).all()
            ]

    before = set(readiness_results())

    heartbeat = client.post(
        "/v1/runtime/heartbeat",
        headers=runtime_headers(
            client.seeded["credential"], run_id=run["id"], key="paused-hb"
        ),
        json={
            "runtime_boot_id": "boot-000000000099",
            "sequence": 1,
            "runtime_status": "healthy",
            "runtime_language": "python/3.14",
            "strategy_status": "evaluating",
            "uptime_seconds": 7,
            "metadata": {},
        },
    )

    # Health heartbeat is still accepted.
    assert heartbeat.status_code in {200, 201}, heartbeat.text
    # But no readiness result or event was written while paused.
    assert set(readiness_results()) == before
    assert "heartbeat" not in set(readiness_results())
    assert "runtime.readiness.heartbeat" not in set(readiness_events())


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
                runtime_protocol_version="3.0",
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
            # The run was recorded under the pinned 3.0 policy; advancing the
            # supported protocol must strand it as STALE.
            monkeypatch.setattr(settings, "runtime_protocol_supported", "4.0")
        else:
            monkeypatch.setattr(settings, "runtime_sdk_supported", "0.4.0")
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
            protocol_version="3.0",
            sdk_version="0.3.0",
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


@pytest.mark.parametrize("mutation", ["heartbeat", "decision", "log", "intent"])
def test_successful_readiness_mutation_rolls_back_when_attestation_fails(
    client, monkeypatch, mutation
):
    """A successful resource and its readiness observation are one commit."""
    from app.v1 import runtime_routes

    run = start_run(client, f"readiness-atomic-start-{mutation}")

    def fail_attestation(*_args, **_kwargs):
        raise RuntimeError("forced readiness attestation failure")

    monkeypatch.setattr(runtime_routes, "attest_readiness_result", fail_attestation)
    base = runtime_headers(client.seeded["credential"], run_id=run["id"])
    requests = {
        "heartbeat": (
            "/v1/runtime/heartbeat",
            base,
            {
                "runtime_boot_id": "readiness-atomic-boot",
                "sequence": 1,
                "runtime_status": "healthy",
                "runtime_language": "python",
                "strategy_status": "ready",
                "uptime_seconds": 1,
                "metadata": {},
            },
        ),
        "decision": (
            "/v1/runtime/decisions",
            base | {"Idempotency-Key": "readiness-atomic-decision"},
            {"decision_type": "readiness", "summary": "must roll back"},
        ),
        "log": (
            "/v1/runtime/logs",
            base | {"Idempotency-Key": "readiness-atomic-log"},
            {
                "batch_id": "readiness-atomic-log-batch",
                "logs": [{"level": "info", "message": "must roll back", "metadata": {}}],
            },
        ),
        "intent": (
            "/v1/runtime/trade-intents",
            base | {"Idempotency-Key": "readiness-atomic-intent"},
            {
                "client_intent_id": "readiness-atomic-client-intent",
                "market": "BTC-PERP",
                "action": "open",
                "side": "long",
                "notional_usd": "1",
            },
        ),
    }
    path, headers, payload = requests[mutation]
    with pytest.raises(RuntimeError, match="forced readiness attestation failure"):
        client.post(path, headers=headers, json=payload)

    with Session(client.engine) as session:
        observed = session.exec(
            select(ReadinessResult).where(
                ReadinessResult.readiness_run_id == run["id"]
            )
        ).all()
        assert [item.test_name for item in observed] == ["authentication"]
        if mutation == "heartbeat":
            deployment = session.get(
                AgentDeployment, client.seeded["deployment_id"]
            )
            assert deployment.accepted_heartbeat_sequence is None
            assert session.exec(
                select(RuntimeEvent).where(
                    RuntimeEvent.event_type.in_(
                        ["runtime.heartbeat", "runtime.readiness.heartbeat"]
                    )
                )
            ).all() == []
        elif mutation == "decision":
            assert session.exec(select(V1AgentDecision)).all() == []
            assert session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.endpoint == "runtime.decisions"
                )
            ).all() == []
        elif mutation == "log":
            assert session.exec(
                select(RuntimeEvent).where(RuntimeEvent.event_type == "runtime.logs")
            ).all() == []
        else:
            assert session.exec(select(TradeIntent)).all() == []
            assert session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.endpoint == "runtime.trade-intents"
                )
            ).all() == []


def test_attestation_serializes_with_finalize_and_cannot_arrive_late(
    client, monkeypatch
):
    from app.v1 import readiness

    run = start_run(client, "readiness-race-finalize-start")
    monkeypatch.setattr(
        readiness, "REQUIRED_READINESS_TESTS", ("authentication", "context")
    )
    paused_before_insert = Event()
    release_insert = Event()
    finalize_done = Event()
    outcomes: dict[str, object] = {}

    def pause_attestation_insert(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ):
        normalized = " ".join(statement.lower().split())
        if (
            current_thread().name == "attestation-worker"
            and normalized.startswith("select")
            and "from readiness_results" in normalized
            and not paused_before_insert.is_set()
        ):
            paused_before_insert.set()
            if not release_insert.wait(timeout=5):
                raise RuntimeError("attestation race was not released")

    event.listen(client.engine, "after_cursor_execute", pause_attestation_insert)

    def attest():
        try:
            with Session(client.engine) as session:
                result = readiness.attest_readiness_result(
                    session,
                    runtime_principal(client),
                    run["id"],
                    "context",
                    request_id="attestation-race-request",
                    referenced_resource_type="deployment",
                    referenced_resource_id=str(client.seeded["deployment_id"]),
                )
                session.commit()
                outcomes["attestation"] = result.id
        except Exception as error:  # pragma: no cover - asserted below
            outcomes["attestation"] = error

    def finalize():
        try:
            with Session(client.engine) as session:
                finalized = readiness.finalize_readiness_run(
                    session,
                    runtime_principal(client),
                    run["id"],
                    "readiness-race-finalize-key",
                    request_id="finalize-race-request",
                )
                outcomes["finalize"] = finalized.status
        except Exception as error:  # pragma: no cover - asserted below
            outcomes["finalize"] = error
        finally:
            finalize_done.set()

    attestation_thread = Thread(target=attest, name="attestation-worker")
    finalizer_thread = Thread(target=finalize, name="finalize-worker")
    try:
        attestation_thread.start()
        assert paused_before_insert.wait(timeout=5)
        finalizer_thread.start()
        finalizer_was_blocked = not finalize_done.wait(timeout=0.5)
        release_insert.set()
        attestation_thread.join(timeout=5)
        finalizer_thread.join(timeout=5)
    finally:
        release_insert.set()
        event.remove(client.engine, "after_cursor_execute", pause_attestation_insert)

    assert finalizer_was_blocked
    assert not attestation_thread.is_alive()
    assert not finalizer_thread.is_alive()
    assert not isinstance(outcomes["attestation"], Exception), outcomes
    assert outcomes["finalize"] == "passed", outcomes
    with Session(client.engine) as session:
        stored = session.get(ReadinessRun, run["id"])
        context = session.exec(
            select(ReadinessResult).where(
                ReadinessResult.readiness_run_id == run["id"],
                ReadinessResult.test_name == "context",
            )
        ).one()
        assert stored.status == "passed"
        assert context.completed_at <= stored.completed_at


def test_duplicate_first_observations_load_the_immutable_winner(client):
    from app.v1 import readiness

    run = start_run(client, "readiness-race-duplicate-start")
    first_paused = Event()
    release_first = Event()
    second_done = Event()
    outcomes: dict[str, object] = {}

    def pause_first_select(_conn, _cursor, statement, _parameters, _context, _executemany):
        normalized = " ".join(statement.lower().split())
        if (
            current_thread().name == "first-observer"
            and normalized.startswith("select")
            and "from readiness_results" in normalized
            and not first_paused.is_set()
        ):
            first_paused.set()
            if not release_first.wait(timeout=5):
                raise RuntimeError("duplicate observation race was not released")

    event.listen(client.engine, "after_cursor_execute", pause_first_select)

    def observe(name: str):
        try:
            with Session(client.engine) as session:
                result = readiness.attest_readiness_result(
                    session,
                    runtime_principal(client),
                    run["id"],
                    "context",
                    request_id=f"{name}-request",
                    referenced_resource_type="deployment",
                    referenced_resource_id=str(client.seeded["deployment_id"]),
                )
                result_id = result.id
                session.commit()
                outcomes[name] = result_id
        except Exception as error:  # pragma: no cover - asserted below
            outcomes[name] = error
        finally:
            if name == "second":
                second_done.set()

    first = Thread(target=lambda: observe("first"), name="first-observer")
    second = Thread(target=lambda: observe("second"), name="second-observer")
    try:
        first.start()
        assert first_paused.wait(timeout=5)
        second.start()
        second_was_blocked = not second_done.wait(timeout=0.5)
        release_first.set()
        first.join(timeout=5)
        second.join(timeout=5)
    finally:
        release_first.set()
        event.remove(client.engine, "after_cursor_execute", pause_first_select)

    assert second_was_blocked
    assert not first.is_alive()
    assert not second.is_alive()
    assert not isinstance(outcomes["first"], Exception), outcomes
    assert outcomes["first"] == outcomes["second"], outcomes
    with Session(client.engine) as session:
        rows = session.exec(
            select(ReadinessResult).where(
                ReadinessResult.readiness_run_id == run["id"],
                ReadinessResult.test_name == "context",
            )
        ).all()
        assert len(rows) == 1


def test_competing_finalizers_have_one_winner_and_no_stranded_loser_claim(
    client, monkeypatch
):
    from app.v1 import readiness
    from app.v1.errors import V1Error

    run = start_run(client, "readiness-race-finalizers-start")
    original_claim = readiness.claim_idempotency
    contenders_ready = Barrier(2)

    def synchronized_claim(
        session, principal_type, principal_id, endpoint, key, payload, **kwargs
    ):
        if endpoint == "runtime.readiness-runs.finalize":
            contenders_ready.wait(timeout=5)
        return original_claim(
            session,
            principal_type,
            principal_id,
            endpoint,
            key,
            payload,
            **kwargs,
        )

    monkeypatch.setattr(readiness, "claim_idempotency", synchronized_claim)

    def finalize(key: str):
        try:
            with Session(client.engine) as session:
                finalized = readiness.finalize_readiness_run(
                    session,
                    runtime_principal(client),
                    run["id"],
                    key,
                    request_id=f"request-{key}",
                )
                return key, "ok", finalized.status
        except V1Error as error:
            return key, "error", error.code.value

    keys = ("readiness-finalizer-alpha", "readiness-finalizer-beta")
    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(finalize, keys))

    winners = [item for item in outcomes if item[1] == "ok"]
    losers = [item for item in outcomes if item[1] == "error"]
    assert len(winners) == 1, outcomes
    assert len(losers) == 1, outcomes
    assert losers[0][2] == "READINESS_RESTRICTED", outcomes

    monkeypatch.setattr(readiness, "claim_idempotency", original_claim)
    winner_key = winners[0][0]
    loser_key = losers[0][0]
    replay = client.post(
        f"/v1/runtime/readiness-runs/{run['id']}/finalize",
        headers=runtime_headers(client.seeded["credential"], key=winner_key),
        json={},
    )
    loser_retry = client.post(
        f"/v1/runtime/readiness-runs/{run['id']}/finalize",
        headers=runtime_headers(client.seeded["credential"], key=loser_key),
        json={},
    )
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert loser_retry.status_code == 409
    assert loser_retry.json()["code"] == "READINESS_RESTRICTED"
    with Session(client.engine) as session:
        claims = session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.endpoint == "runtime.readiness-runs.finalize"
            )
        ).all()
        assert len(claims) == 1
        assert claims[0].idempotency_key == winner_key
        assert claims[0].status == "completed"
        finalized_events = session.exec(
            select(RuntimeEvent).where(
                RuntimeEvent.event_type == "readiness.finalized",
                RuntimeEvent.readiness_run_id == run["id"],
            )
        ).all()
        assert len(finalized_events) == 1


def test_running_run_claim_is_postgresql_portable_and_result_key_is_unique(client):
    from app.v1 import readiness

    statement = readiness._running_run_claim_statement(
        runtime_principal(client), start_run(client, "readiness-pg-lock-start")["id"]
    )
    compiled = str(
        statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert compiled.startswith("update readiness_runs set status=readiness_runs.status")
    assert "readiness_runs.status = 'running'" in compiled
    for column in (
        "agent_id",
        "deployment_id",
        "agent_version_id",
        "credential_id",
        "protocol_version",
        "sdk_version",
        "runtime_version",
    ):
        assert f"readiness_runs.{column}" in compiled
    assert "returning readiness_runs.id" in compiled

    unique_index = next(
        index
        for index in ReadinessResult.__table__.indexes
        if index.name == "uq_readiness_run_test"
    )
    assert unique_index.unique is True
    index_sql = str(CreateIndex(unique_index).compile(dialect=postgresql.dialect())).lower()
    assert index_sql == (
        "create unique index uq_readiness_run_test on readiness_results "
        "(readiness_run_id, test_name)"
    )
