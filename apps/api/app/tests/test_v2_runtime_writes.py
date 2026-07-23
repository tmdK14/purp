from __future__ import annotations

import json
import sqlite3
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, Market, MarketSnapshot, StrategyAgent, Venue
from app.services import queries
from app.v1.credentials import generate_agent_key
from app.v1.idempotency import claim_idempotency
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    Fill,
    IdempotencyRecord,
    Order,
    Position,
    ReadinessRun,
    RiskDecision,
    RuntimeEvent,
    TradeIntent,
    User,
    V1AgentDecision,
    Vault,
    VaultRiskLimits,
)


OWNER = "0x" + "8" * 40
WRITE_SCOPES = ["decision:write", "logs:write", "trade:propose"]


def _headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "2.0",
        "X-Purp-SDK-Version": "0.2.0",
        "X-Purp-Runtime-Version": "runtime-writes-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _decision_payload(**overrides):
    payload = {
        "decision_type": "market_assessment",
        "summary": "Hold while the signal is flat",
        "reasoning": "The normalized signal did not cross its threshold.",
        "evidence": [{"signal": "flat", "value": "0"}],
        "confidence": "0.75",
    }
    return payload | overrides


def _log_payload(**overrides):
    payload = {
        "batch_id": "boot-1-batch-1",
        "logs": [{"level": "info", "message": "runtime connected", "metadata": {}}],
    }
    return payload | overrides


def _intent_payload(**overrides):
    payload = {
        "client_intent_id": "client-intent-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "10",
        "reason": "Structural validation only",
        "confidence": "0.6",
        "metadata": {"strategy": "deterministic-test"},
    }
    return payload | overrides


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "runtime-writes-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 8)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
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
            name="Runtime Writes Cat",
            slug="runtime-writes-cat",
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
            name="Runtime Writes Vault",
            base_asset="USDC",
            mode="paper",
            status="active",
            net_asset_value=Decimal("10000"),
            cash_balance=Decimal("10000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_order_notional=Decimal("500"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="runtime-writes-spec",
            owner_address=OWNER,
            idempotency_key="runtime-writes-deployment",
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
                mark_price=61000.5,
                volume_24h=100.75,
            )
        )
        session.commit()
        session.refresh(agent)
        session.refresh(version)
        session.refresh(vault)
        session.refresh(deployment)

        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=WRITE_SCOPES,
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        readiness = ReadinessRun(
            agent_id=agent.id,
            deployment_id=deployment.id,
            agent_version_id=version.id,
            credential_id=credential.id,
            protocol_version="2.0",
            sdk_version="0.2.0",
            runtime_version="runtime-writes-test/1.0",
            validity_fingerprint="runtime-writes-fingerprint",
        )
        session.add(readiness)
        session.commit()
        session.refresh(readiness)
        seeded = {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "credential": generated.plaintext,
            "readiness_run_id": readiness.id,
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
    value.runtime_headers = lambda key: _headers(seeded["credential"], key)
    yield value
    value.close()
    app.dependency_overrides.clear()


def test_decision_is_bounded_idempotent_and_server_attributed(client):
    response = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers("decision-0001"),
        json=_decision_payload(),
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "recorded"
    with Session(client.engine) as session:
        decision = session.exec(select(V1AgentDecision)).one()
        assert (decision.agent_id, decision.agent_version_id, decision.deployment_id) == (
            client.seeded["agent_id"],
            client.seeded["version_id"],
            client.seeded["deployment_id"],
        )
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.status == "completed"
        assert claim.resource_type == "decision"
        assert claim.resource_id == str(decision.id)


def test_durable_claim_stays_atomic_with_the_caller_transaction_on_sqlite(client):
    with Session(client.engine) as session:
        claim_idempotency(
            session,
            "runtime",
            str(client.seeded["credential_id"]),
            "runtime.decisions",
            "decision-atomic-rollback",
            _decision_payload(),
        )
        session.rollback()

    with Session(client.engine) as session:
        assert session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.idempotency_key == "decision-atomic-rollback"
            )
        ).all() == []


def test_decision_replay_is_payload_bound_and_does_not_duplicate(client):
    headers = client.runtime_headers("decision-replay-1")
    assert client.post("/v1/runtime/decisions", headers=headers, json=_decision_payload()).status_code == 201
    replay = client.post("/v1/runtime/decisions", headers=headers, json=_decision_payload())
    conflict = client.post(
        "/v1/runtime/decisions",
        headers=headers,
        json=_decision_payload(summary="Changed payload"),
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(V1AgentDecision)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


def test_completed_decision_is_classified_before_mutable_size_and_linkage(
    client, monkeypatch
):
    with Session(client.engine) as session:
        linked_intent = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"],
            vault_id=client.seeded["vault_id"],
            client_intent_id="decision-replay-link",
            idempotency_key="decision-replay-link-key",
            market="BTC-PERP",
            side="long",
        )
        session.add(linked_intent)
        session.commit()
        session.refresh(linked_intent)
        linked_intent_id = linked_intent.id

    key = "decision-mutable-replay"
    payload = _decision_payload(trade_intent_id=linked_intent_id)
    headers = client.runtime_headers(key)
    assert client.post(
        "/v1/runtime/decisions", headers=headers, json=payload
    ).status_code == 201

    with Session(client.engine) as session:
        linked_intent = session.get(TradeIntent, linked_intent_id)
        linked_intent.deployment_id = client.seeded["deployment_id"] + 1000
        session.add(linked_intent)
        session.commit()
    monkeypatch.setattr(settings, "runtime_decision_max_bytes", 1)

    replay = client.post("/v1/runtime/decisions", headers=headers, json=payload)
    conflict = client.post(
        "/v1/runtime/decisions",
        headers=headers,
        json=payload | {"summary": "Changed completed payload"},
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(V1AgentDecision)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


def test_decision_service_preclassifies_before_calling_mutable_validators(
    client, monkeypatch
):
    from app.v1 import runtime_telemetry
    from app.v1.errors import V1Error
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.schemas import DecisionRequest

    key = "decision-service-preclassification"
    payload = _decision_payload()
    assert client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers(key),
        json=payload,
    ).status_code == 201

    principal = RuntimePrincipal(
        credential_id=client.seeded["credential_id"],
        key_prefix="abcdefghijk",
        agent_id=client.seeded["agent_id"],
        deployment_id=client.seeded["deployment_id"],
        environment="paper",
        scopes=frozenset({"decision:write"}),
        agent_version_id=client.seeded["version_id"],
        agent_version_number=1,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="runtime-writes-test/1.0",
    )
    monkeypatch.setattr(
        runtime_telemetry,
        "_require_payload_size",
        lambda *_args, **_kwargs: pytest.fail("mutable size validation was called"),
    )
    monkeypatch.setattr(
        runtime_telemetry,
        "_validate_intent_link",
        lambda *_args, **_kwargs: pytest.fail("mutable linkage validation was called"),
    )

    with Session(client.engine) as session, pytest.raises(V1Error) as exc:
        runtime_telemetry.write_decision(
            session, principal, DecisionRequest(**payload), key
        )

    assert exc.value.code == "IDEMPOTENCY_REPLAY"


def test_decision_confidence_and_payload_size_fail_before_persistence(client, monkeypatch):
    invalid = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers("decision-invalid-confidence"),
        json=_decision_payload(confidence="1.01"),
    )
    monkeypatch.setattr(settings, "runtime_decision_max_bytes", 256)
    oversized = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers("decision-oversized"),
        json=_decision_payload(reasoning="x" * 500),
    )

    assert invalid.status_code == 422
    assert invalid.json()["code"] == "VALIDATION_ERROR"
    assert oversized.status_code == 413
    assert oversized.json()["code"] == "PAYLOAD_TOO_LARGE"
    with Session(client.engine) as session:
        assert session.exec(select(V1AgentDecision)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_decision_intent_linkage_must_match_authenticated_deployment(client):
    with Session(client.engine) as session:
        foreign = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"] + 1000,
            vault_id=client.seeded["vault_id"],
            client_intent_id="foreign-intent",
            idempotency_key="foreign-intent-key",
            market="BTC-PERP",
            side="long",
        )
        session.add(foreign)
        session.commit()
        session.refresh(foreign)
        foreign_id = foreign.id

    response = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers("decision-foreign-link"),
        json=_decision_payload(trade_intent_id=foreign_id),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    with Session(client.engine) as session:
        assert session.exec(select(V1AgentDecision)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_log_batch_redacts_on_ingress_and_stores_one_event(client):
    secret = "purp_test_abcdefghijk_" + "z" * 43
    response = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-batch-0001"),
        json=_log_payload(
            logs=[
                {
                    "level": "info",
                    "message": f"Authorization: Bearer token {secret}",
                    "metadata": {"OPENAI_API_KEY": "sk-test-secret"},
                },
                {"level": "warning", "message": "retry disabled", "metadata": {}},
            ]
        ),
    )

    assert response.status_code == 201, response.text
    with Session(client.engine) as session:
        event = session.exec(select(RuntimeEvent)).one()
        stored = json.dumps(event.payload)
        assert event.credential_id == client.seeded["credential_id"]
        assert event.request_id == response.headers["x-request-id"]
        assert secret not in stored
        assert "Bearer token" not in stored
        assert "sk-test-secret" not in stored
        assert len(event.payload["logs"]) == 2
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_runtime_text_normalization_removes_all_control_characters(client):
    controls = "before\u0000\u007f\u0085\u202a\u202e\u2066\u200dafter"
    decision = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers("decision-controls"),
        json=_decision_payload(
            summary=controls,
            reasoning=controls,
            evidence=[{"label": controls}],
        ),
    )
    logs = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-controls"),
        json=_log_payload(
            logs=[
                {
                    "level": "info",
                    "message": controls,
                    "metadata": {"label": controls},
                }
            ]
        ),
    )
    intent = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-controls"),
        json=_intent_payload(
            client_intent_id="client-controls",
            reason=controls,
            metadata={"label": controls},
        ),
    )
    assert decision.status_code == 201
    assert logs.status_code == 201
    assert intent.status_code == 201

    with Session(client.engine) as session:
        stored_decision = session.exec(select(V1AgentDecision)).one()
        stored_event = session.exec(
            select(RuntimeEvent).where(RuntimeEvent.event_type == "runtime.logs")
        ).one()
        stored_intent = session.exec(select(TradeIntent)).one()
        stored_text = [
            stored_decision.summary,
            stored_decision.reasoning,
            stored_decision.evidence[0]["label"],
            stored_event.payload["logs"][0]["message"],
            stored_event.payload["logs"][0]["metadata"]["label"],
            stored_intent.reason,
            stored_intent.metadata_["label"],
        ]
        assert all(
            unicodedata.category(character) not in {"Cc", "Cf"}
            for value in stored_text
            for character in value
        )


def test_runtime_json_rejects_keys_that_collide_after_control_removal(client):
    response = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-colliding-normalized-keys"),
        json=_log_payload(
            logs=[
                {
                    "level": "info",
                    "message": "safe",
                    "metadata": {"label\u202e": "hidden", "label": "visible"},
                }
            ]
        ),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    with Session(client.engine) as session:
        assert session.exec(select(RuntimeEvent)).all() == []


def test_runtime_json_rejects_integers_too_large_for_stable_canonical_hashing():
    from pydantic import ValidationError

    from app.v1.schemas import LogBatchRequest, TradeIntentRequest

    enormous = 1 << 15000
    with pytest.raises(ValidationError):
        LogBatchRequest(
            **_log_payload(
                logs=[
                    {
                        "level": "info",
                        "message": "bounded",
                        "metadata": {"value": enormous},
                    }
                ]
            )
        )
    with pytest.raises(ValidationError):
        TradeIntentRequest(**_intent_payload(metadata={"value": enormous}))


def test_log_batch_carries_only_a_server_validated_readiness_reference(client):
    response = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-readiness-reference"),
        json=_log_payload(readiness_run_id=client.seeded["readiness_run_id"]),
    )

    assert response.status_code == 201
    with Session(client.engine) as session:
        event = session.exec(select(RuntimeEvent)).one()
        assert event.readiness_run_id == client.seeded["readiness_run_id"]
        assert event.request_id == response.headers["x-request-id"]


def test_changed_log_batch_duplicate_is_conflict_without_durable_replay_row(client):
    headers = client.runtime_headers("log-transport-key-1")
    assert client.post("/v1/runtime/logs", headers=headers, json=_log_payload()).status_code == 201
    replay = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-transport-key-2"),
        json=_log_payload(logs=[{"level": "error", "message": "changed", "metadata": {}}]),
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(RuntimeEvent)).all()) == 1
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_log_batch_secret_changes_are_conflicts_while_plaintext_stays_redacted(client):
    first_secret = "purp_test_abcdefghijk_" + "a" * 43
    second_secret = "purp_test_abcdefghijk_" + "b" * 43
    first_payload = _log_payload(
        batch_id="secret-exactness-batch",
        logs=[
            {
                "level": "info",
                "message": first_secret,
                "metadata": {},
            }
        ],
    )
    assert client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-secret-exactness"),
        json=first_payload,
    ).status_code == 201

    replay = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-secret-exactness-replay"),
        json=first_payload,
    )
    conflict = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-secret-exactness-conflict"),
        json=first_payload
        | {
            "logs": [
                {
                    "level": "info",
                    "message": second_secret,
                    "metadata": {},
                }
            ]
        },
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        stored = json.dumps(session.exec(select(RuntimeEvent)).one().payload)
        assert first_secret not in stored
        assert second_secret not in stored


def test_legacy_log_batch_with_redacted_input_has_unknowable_exactness(client):
    secret = "purp_test_abcdefghijk_" + "c" * 43
    payload = _log_payload(
        batch_id="legacy-redacted-exactness",
        logs=[{"level": "info", "message": secret, "metadata": {}}],
    )
    assert client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("legacy-redacted-first"),
        json=payload,
    ).status_code == 201

    with Session(client.engine) as session:
        event = session.exec(
            select(RuntimeEvent).where(
                RuntimeEvent.log_batch_id == "legacy-redacted-exactness"
            )
        ).one()
        stored_payload = dict(event.payload)
        stored_payload.pop("_request_hash")
        event.payload = stored_payload
        session.add(event)
        session.commit()

    retry = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("legacy-redacted-retry"),
        json=payload,
    )

    assert retry.status_code == 409
    assert retry.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_legacy_log_batch_replays_when_raw_and_stored_safe_payloads_match(client):
    payload = _log_payload(
        batch_id="legacy-safe-exactness",
        logs=[{"level": "info", "message": "ordinary log", "metadata": {}}],
    )
    assert client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("legacy-safe-first"),
        json=payload,
    ).status_code == 201

    with Session(client.engine) as session:
        event = session.exec(
            select(RuntimeEvent).where(
                RuntimeEvent.log_batch_id == "legacy-safe-exactness"
            )
        ).one()
        stored_payload = dict(event.payload)
        stored_payload.pop("_request_hash")
        event.payload = stored_payload
        session.add(event)
        session.commit()

    retry = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("legacy-safe-retry"),
        json=payload,
    )

    assert retry.status_code == 409
    assert retry.json()["code"] == "IDEMPOTENCY_REPLAY"


def test_completed_log_batch_is_classified_before_mutable_validation(client, monkeypatch):
    payload = _log_payload(readiness_run_id=client.seeded["readiness_run_id"])
    assert client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-mutable-first"),
        json=payload,
    ).status_code == 201

    with Session(client.engine) as session:
        run = session.get(ReadinessRun, client.seeded["readiness_run_id"])
        run.status = "completed"
        session.add(run)
        session.commit()
    monkeypatch.setattr(settings, "runtime_log_batch_max_items", 0)
    monkeypatch.setattr(settings, "runtime_log_batch_max_bytes", 1)

    replay = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-mutable-replay"),
        json=payload,
    )
    conflict = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-mutable-conflict"),
        json=payload | {
            "logs": [{"level": "error", "message": "changed", "metadata": {}}]
        },
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(RuntimeEvent)).all()) == 1
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_competing_log_batch_insert_is_classified_as_replay_without_retry(tmp_path, monkeypatch):
    from app.v1 import runtime_telemetry
    from app.v1.errors import V1Error
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.schemas import LogBatchRequest

    engine = create_engine(f"sqlite:///{tmp_path / 'runtime-log-race.db'}")
    SQLModel.metadata.create_all(
        engine, tables=[AgentApiKey.__table__, RuntimeEvent.__table__]
    )
    principal = RuntimePrincipal(
        credential_id=7,
        key_prefix="abcdefghijk",
        agent_id=11,
        deployment_id=13,
        environment="paper",
        scopes=frozenset({"logs:write"}),
        agent_version_id=17,
        agent_version_number=1,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="race-test/1.0",
    )
    request = LogBatchRequest(**_log_payload(batch_id="raced-log-batch"))
    with Session(engine) as session:
        session.add(
            AgentApiKey(
                id=principal.credential_id,
                agent_id=principal.agent_id,
                deployment_id=principal.deployment_id,
                key_prefix=principal.key_prefix,
                key_hash="a" * 64,
                scopes=["logs:write"],
            )
        )
        session.commit()
    original_load = runtime_telemetry._load_log_batch
    calls = 0

    def load_after_competing_insert(session, credential_id, batch_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            with Session(engine) as competitor:
                competitor.add(
                    RuntimeEvent(
                        agent_id=principal.agent_id,
                        deployment_id=principal.deployment_id,
                        event_type="runtime.logs",
                        credential_id=principal.credential_id,
                        log_batch_id=request.batch_id,
                        payload={
                            "batch_id": request.batch_id,
                            "logs": [
                                entry.model_dump(mode="json")
                                for entry in request.logs
                            ],
                        },
                    )
                )
                competitor.commit()
            return None
        return original_load(session, credential_id, batch_id)

    monkeypatch.setattr(runtime_telemetry, "_load_log_batch", load_after_competing_insert)
    with Session(engine) as session:
        with pytest.raises(V1Error) as exc:
            runtime_telemetry.write_log_batch(
                session,
                principal,
                request,
                request_id="req_" + "a" * 32,
            )
        assert exc.value.code == "IDEMPOTENCY_REPLAY"

    with Session(engine) as session:
        assert len(session.exec(select(RuntimeEvent)).all()) == 1


def test_idempotency_integrity_diagnostics_match_only_the_expected_unique_collision():
    from app.v1 import idempotency

    class PostgreSQLError(Exception):
        def __init__(self, constraint_name: str, sqlstate: str | None = "23505") -> None:
            super().__init__(constraint_name)
            self.diag = SimpleNamespace(constraint_name=constraint_name)
            self.sqlstate = sqlstate

    expected_postgres = IntegrityError(
        "INSERT", {}, PostgreSQLError("uq_idempotency_principal_endpoint_key")
    )
    unrelated_postgres = IntegrityError(
        "INSERT", {}, PostgreSQLError("uq_runtime_event_log_batch")
    )
    wrong_postgres_diagnostic = IntegrityError(
        "INSERT",
        {},
        PostgreSQLError("uq_idempotency_principal_endpoint_key", "23503"),
    )
    missing_postgres_diagnostic = IntegrityError(
        "INSERT",
        {},
        PostgreSQLError("uq_idempotency_principal_endpoint_key", None),
    )
    expected_sqlite = IntegrityError(
        "INSERT",
        {},
        sqlite3.IntegrityError(
            "UNIQUE constraint failed: idempotency_records.principal_type, "
            "idempotency_records.principal_id, idempotency_records.endpoint, "
            "idempotency_records.idempotency_key"
        ),
    )
    extra_sqlite_column = IntegrityError(
        "INSERT",
        {},
        sqlite3.IntegrityError(
            "UNIQUE constraint failed: idempotency_records.principal_type, "
            "idempotency_records.principal_id, idempotency_records.endpoint, "
            "idempotency_records.idempotency_key, idempotency_records.status"
        ),
    )

    classify = idempotency.is_expected_unique_violation
    expected = {
        "constraint": "uq_idempotency_principal_endpoint_key",
        "sqlite_columns": (
            "idempotency_records.principal_type",
            "idempotency_records.principal_id",
            "idempotency_records.endpoint",
            "idempotency_records.idempotency_key",
        ),
    }
    assert classify(expected_postgres, **expected) is True
    assert classify(expected_sqlite, **expected) is True
    assert classify(unrelated_postgres, **expected) is False
    assert classify(wrong_postgres_diagnostic, **expected) is False
    assert classify(missing_postgres_diagnostic, **expected) is False
    assert classify(extra_sqlite_column, **expected) is False


def test_idempotency_collision_reload_is_single_and_unrelated_errors_propagate(
    monkeypatch,
):
    from app.v1 import idempotency

    expected = IntegrityError(
        "INSERT",
        {},
        sqlite3.IntegrityError(
            "UNIQUE constraint failed: idempotency_records.principal_type, "
            "idempotency_records.principal_id, idempotency_records.endpoint, "
            "idempotency_records.idempotency_key"
        ),
    )
    unrelated = IntegrityError(
        "INSERT", {}, sqlite3.IntegrityError("NOT NULL constraint failed: records.name")
    )
    reloads = 0

    def missing_winner(*_args, **_kwargs):
        nonlocal reloads
        reloads += 1
        return None

    monkeypatch.setattr(idempotency, "load_claim", missing_winner)
    session = SimpleNamespace(expire_all=lambda: None)

    with pytest.raises(IntegrityError) as unrelated_exc:
        idempotency._raise_collision_winner(
            session,
            unrelated,
            "runtime",
            "7",
            "runtime.decisions",
            "key",
            "hash",
            rollback=False,
        )
    assert unrelated_exc.value is unrelated
    assert reloads == 0

    with pytest.raises(IntegrityError) as missing_exc:
        idempotency._raise_collision_winner(
            session,
            expected,
            "runtime",
            "7",
            "runtime.decisions",
            "key",
            "hash",
            rollback=False,
        )
    assert missing_exc.value is expected
    assert reloads == 1


def test_simultaneous_trade_intent_writers_create_one_resource_and_one_claim(
    tmp_path, monkeypatch
):
    from app.v1 import runtime_telemetry
    from app.v1.errors import V1Error
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.schemas import TradeIntentRequest

    engine = create_engine(
        f"sqlite:///{tmp_path / 'runtime-intent-race.db'}",
        connect_args={"timeout": 30},
    )
    SQLModel.metadata.create_all(
        engine, tables=[IdempotencyRecord.__table__, TradeIntent.__table__]
    )
    principal = RuntimePrincipal(
        credential_id=7,
        key_prefix="abcdefghijk",
        agent_id=11,
        deployment_id=13,
        environment="paper",
        scopes=frozenset({"trade:propose"}),
        agent_version_id=17,
        agent_version_number=1,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="race-test/1.0",
    )
    request = TradeIntentRequest(**_intent_payload())
    start = Barrier(2)

    monkeypatch.setattr(
        runtime_telemetry,
        "_paper_vault",
        lambda _session, _principal: SimpleNamespace(id=19),
    )
    monkeypatch.setattr(
        runtime_telemetry,
        "read_runtime_market_data",
        lambda *_args, **_kwargs: [],
    )

    def write_once():
        with Session(engine) as session:
            start.wait(timeout=10)
            try:
                result = runtime_telemetry.submit_structural_intent(
                    session, principal, request, "simultaneous-intent-key"
                )
                return result.status
            except V1Error as error:
                return error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _index: write_once(), range(2)))

    # Exactly one writer wins. The loser's *code* depends on where it lost:
    # if it reaches the client-intent pre-check after the winner committed its
    # TradeIntent it reports IDEMPOTENCY_CONFLICT, and if it gets as far as
    # claiming idempotency it reports IDEMPOTENCY_REPLAY. Both are correct 409
    # duplicate rejections and both are reachable -- a 400-trial sweep of the
    # loser's start offset produced REPLAY 390 times and CONFLICT 10 times.
    # Pinning one of them made this test flaky at roughly 1 run in 3. What must
    # never vary is the safety invariant asserted below.
    assert outcomes.count("received") == 1
    losing = [outcome for outcome in outcomes if outcome != "received"]
    assert losing in (["IDEMPOTENCY_REPLAY"], ["IDEMPOTENCY_CONFLICT"]), outcomes

    with Session(engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        claims = session.exec(select(IdempotencyRecord)).all()
        assert len(claims) == 1
        assert claims[0].status == "completed"


@pytest.mark.parametrize(
    "payload",
    [
        _log_payload(logs=[{"level": "fatal", "message": "bad", "metadata": {}}]),
        _log_payload(logs=[]),
        _log_payload(agent_id=999),
    ],
)
def test_log_validation_rejects_unsupported_or_identity_inputs_without_writes(client, payload):
    response = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-invalid-" + str(len(json.dumps(payload)))),
        json=payload,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    with Session(client.engine) as session:
        assert session.exec(select(RuntimeEvent)).all() == []


def test_log_batch_count_and_serialized_size_are_enforced_before_persistence(client, monkeypatch):
    too_many = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-too-many"),
        json=_log_payload(
            logs=[{"level": "debug", "message": str(index), "metadata": {}} for index in range(101)]
        ),
    )
    monkeypatch.setattr(settings, "runtime_log_batch_max_bytes", 256)
    too_large = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-too-large"),
        json=_log_payload(logs=[{"level": "info", "message": "x" * 500, "metadata": {}}]),
    )

    assert too_many.status_code == 422
    assert too_large.status_code == 413
    assert too_large.json()["code"] == "PAYLOAD_TOO_LARGE"
    with Session(client.engine) as session:
        assert session.exec(select(RuntimeEvent)).all() == []


def test_configured_log_item_limit_is_enforced_before_persistence(client, monkeypatch):
    monkeypatch.setattr(settings, "runtime_log_batch_max_items", 1)
    response = client.post(
        "/v1/runtime/logs",
        headers=client.runtime_headers("log-configured-count"),
        json=_log_payload(
            logs=[
                {"level": "info", "message": "one", "metadata": {}},
                {"level": "info", "message": "two", "metadata": {}},
            ]
        ),
    )

    assert response.status_code == 413
    assert response.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert response.json()["details"] == {"maximum_items": 1}
    with Session(client.engine) as session:
        assert session.exec(select(RuntimeEvent)).all() == []


def test_live_intent_is_paper_only_server_linked_and_executes_through_risk(client):
    # Phase 3: a non-readiness intent is orchestrated through the risk engine to
    # paper execution. It is approved, an Order and a RiskDecision are created,
    # and the intent is server-attributed to the authenticated deployment.
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-0001"),
        json=_intent_payload(),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["risk_decision"]["decision"] == "approved"
    assert body["order_id"] is not None
    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        assert (intent.agent_id, intent.agent_version_id, intent.deployment_id, intent.vault_id) == (
            client.seeded["agent_id"],
            client.seeded["version_id"],
            client.seeded["deployment_id"],
            client.seeded["vault_id"],
        )
        assert intent.metadata_["execution_enabled"] is True
        assert intent.is_readiness_test is False
        decision = session.exec(select(RiskDecision)).one()
        assert decision.decision == "approved"
        assert decision.trade_intent_id == intent.id
        order = session.exec(select(Order)).one()
        assert order.trade_intent_id == intent.id
        assert order.execution_mode == "paper"


def test_duplicate_intent_has_explicit_payload_bound_replay_and_one_execution(client):
    headers = client.runtime_headers("intent-duplicate-1")
    assert client.post("/v1/runtime/trade-intents", headers=headers, json=_intent_payload()).status_code == 201
    replay = client.post("/v1/runtime/trade-intents", headers=headers, json=_intent_payload())
    conflict = client.post(
        "/v1/runtime/trade-intents",
        headers=headers,
        json=_intent_payload(side="short"),
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    # A replayed key must execute exactly once: one intent, one decision, one
    # order -- the second and third calls create nothing.
    with Session(client.engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1
        assert len(session.exec(select(RiskDecision)).all()) == 1
        assert len(session.exec(select(Order)).all()) == 1


def test_completed_intent_is_classified_before_mutable_semantic_validation(
    client, monkeypatch
):
    key = "intent-mutable-replay"
    payload = _intent_payload(
        client_intent_id="intent-mutable-client",
        notional_usd="1",
        readiness_run_id=client.seeded["readiness_run_id"],
    )
    headers = client.runtime_headers(key)
    assert client.post(
        "/v1/runtime/trade-intents", headers=headers, json=payload
    ).status_code == 201

    with Session(client.engine) as session:
        run = session.get(ReadinessRun, client.seeded["readiness_run_id"])
        run.status = "completed"
        vault = session.get(Vault, client.seeded["vault_id"])
        vault.mode = "restricted_live"
        snapshot = session.exec(select(MarketSnapshot)).one()
        snapshot.timestamp = datetime.now(timezone.utc) - timedelta(hours=1)
        session.add_all([run, vault, snapshot])
        session.commit()
    queries._cache = {"rows": None, "built_at": 0.0}
    monkeypatch.setattr(settings, "runtime_decision_max_bytes", 1)
    monkeypatch.setattr(settings, "readiness_market", "ETH-PERP")
    monkeypatch.setattr(settings, "readiness_notional", Decimal("0.01"))

    replay = client.post("/v1/runtime/trade-intents", headers=headers, json=payload)
    conflict = client.post(
        "/v1/runtime/trade-intents",
        headers=headers,
        json=payload | {"side": "short"},
    )

    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


def test_client_intent_identifier_cannot_be_rebound_to_another_durable_key(client):
    assert client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-client-first"),
        json=_intent_payload(),
    ).status_code == 201

    conflict = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-client-second"),
        json=_intent_payload(),
    )

    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


def test_rotated_credential_cannot_reuse_a_deployment_intent_key(client):
    shared_key = "intent-deployment-shared"
    assert client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers(shared_key),
        json=_intent_payload(client_intent_id="before-rotation"),
    ).status_code == 201

    generated = generate_agent_key("paper", settings.pepper_registry)
    with Session(client.engine) as session:
        replacement = AgentApiKey(
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=WRITE_SCOPES,
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(replacement)
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=_headers(generated.plaintext, shared_key),
        json=_intent_payload(client_intent_id="after-rotation"),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "IDEMPOTENCY_CONFLICT"
    with Session(client.engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/v1/runtime/decisions", _decision_payload()),
        ("/v1/runtime/logs", _log_payload()),
        ("/v1/runtime/trade-intents", _intent_payload()),
    ],
)
def test_secret_shaped_idempotency_key_is_rejected_without_echo_or_storage(
    client, path, payload
):
    secret = client.seeded["credential"]
    response = client.post(path, headers=client.runtime_headers(secret), json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert secret not in response.text
    with Session(client.engine) as session:
        assert session.exec(select(IdempotencyRecord)).all() == []
        assert session.exec(select(V1AgentDecision)).all() == []
        assert session.exec(select(RuntimeEvent)).all() == []
        assert session.exec(select(TradeIntent)).all() == []


def test_secret_shaped_identifier_detection_covers_urlsafe_terminal_hyphen(client):
    secret = "purp_test_abcdefghijk_" + "a" * 42 + "-"
    response = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers(secret),
        json=_decision_payload(),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert secret not in response.text
    with Session(client.engine) as session:
        assert session.exec(select(IdempotencyRecord)).all() == []
        assert session.exec(select(V1AgentDecision)).all() == []


def test_short_sk_identifier_is_valid_but_real_provider_secrets_are_rejected(client):
    from app.v1.redaction import contains_secret

    ordinary_identifier = "sk-run-1"
    provider_secrets = [
        "sk-" + "A" * 48,
        "sk-proj-" + "B" * 48,
        "sk-ant-api03-" + "C" * 48,
    ]

    assert contains_secret(ordinary_identifier) is False
    assert all(contains_secret(secret) for secret in provider_secrets)
    accepted = client.post(
        "/v1/runtime/decisions",
        headers=client.runtime_headers(ordinary_identifier),
        json=_decision_payload(),
    )
    assert accepted.status_code == 201, accepted.text

    for secret in provider_secrets:
        rejected = client.post(
            "/v1/runtime/decisions",
            headers=client.runtime_headers(secret),
            json=_decision_payload(summary=secret[-8:]),
        )
        assert rejected.status_code == 422
        assert rejected.json()["code"] == "VALIDATION_ERROR"
        assert secret not in rejected.text


def test_management_idempotency_dependency_rejects_secret_shaped_values():
    from app.v1.errors import V1Error
    from app.v1.routes import _idempotency_key

    secret = "purp_live_abcdefghijk_" + "z" * 43
    with pytest.raises(V1Error) as exc:
        _idempotency_key(secret)

    assert exc.value.code == "VALIDATION_ERROR"
    assert secret not in exc.value.message
    assert secret not in str(exc.value.details)


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/v1/runtime/logs", _log_payload()),
        ("/v1/runtime/trade-intents", _intent_payload()),
    ],
)
def test_secret_shaped_runtime_identifier_is_rejected_without_echo_or_storage(
    client, path, payload
):
    secret = client.seeded["credential"]
    field = "batch_id" if path.endswith("logs") else "client_intent_id"
    response = client.post(
        path,
        headers=client.runtime_headers("safe-identifier-key"),
        json=payload | {field: secret},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert secret not in response.text
    with Session(client.engine) as session:
        assert session.exec(select(IdempotencyRecord)).all() == []
        assert session.exec(select(RuntimeEvent)).all() == []
        assert session.exec(select(TradeIntent)).all() == []


def test_live_intent_unavailable_market_rolls_back_without_partial_claim(client):
    # An absent market fails hard in load_risk_context before any decision
    # exists, so nothing durable is written: no intent, no claim.
    unsupported = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-unsupported"),
        json=_intent_payload(client_intent_id="unsupported", market="ETH-PERP"),
    )

    assert unsupported.status_code == 409
    assert unsupported.json()["code"] == "MARKET_UNAVAILABLE"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_live_intent_stale_market_is_a_durable_risk_rejection(client):
    # A stale market is a risk-rule rejection (STALE_MARKET_DATA), which -- unlike
    # an infrastructure failure -- is a recorded fact: the intent is persisted as
    # rejected with its decision, and idempotency is completed.
    with Session(client.engine) as session:
        snapshot = session.exec(select(MarketSnapshot)).one()
        snapshot.timestamp = datetime.now(timezone.utc) - timedelta(hours=1)
        session.add(snapshot)
        session.commit()
    queries._cache = {"rows": None, "built_at": 0.0}
    stale = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-stale"),
        json=_intent_payload(client_intent_id="stale"),
    )

    assert stale.status_code == 422
    assert stale.json()["code"] == "RISK_REJECTED"
    assert stale.json()["details"]["reason_code"] == "STALE_MARKET_DATA"
    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        assert intent.status == "rejected"
        decision = session.exec(select(RiskDecision)).one()
        assert decision.reason_code == "STALE_MARKET_DATA"
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.status == "completed"


def test_readiness_intent_is_flagged_bounded_and_server_evidence_linked(client):
    run_id = client.seeded["readiness_run_id"]
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("readiness-intent-1"),
        json=_intent_payload(
            client_intent_id="readiness-client-1",
            notional_usd="1",
            readiness_run_id=run_id,
        ),
    )

    assert response.status_code == 201, response.text
    assert response.json()["readiness_run_id"] == run_id
    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        claim = session.exec(select(IdempotencyRecord)).one()
        assert intent.readiness_run_id == run_id
        assert intent.is_readiness_test is True
        assert intent.metadata_["phase"] == "readiness"
        assert claim.resource_id == str(intent.id)


def test_readiness_intent_rejects_oversize_notional_and_foreign_run(client):
    oversized = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("readiness-oversized"),
        json=_intent_payload(
            client_intent_id="readiness-oversized",
            notional_usd="2",
            readiness_run_id=client.seeded["readiness_run_id"],
        ),
    )
    with Session(client.engine) as session:
        foreign = ReadinessRun(
            agent_id=client.seeded["agent_id"] + 1000,
            deployment_id=client.seeded["deployment_id"] + 1000,
            agent_version_id=client.seeded["version_id"] + 1000,
            credential_id=client.seeded["credential_id"] + 1000,
            protocol_version="2.0",
            sdk_version="0.2.0",
            runtime_version="foreign",
            validity_fingerprint="foreign",
        )
        session.add(foreign)
        session.commit()
        session.refresh(foreign)
        foreign_id = foreign.id
    foreign_response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("readiness-foreign"),
        json=_intent_payload(
            client_intent_id="readiness-foreign",
            notional_usd="1",
            readiness_run_id=foreign_id,
        ),
    )

    assert oversized.status_code == 409
    assert oversized.json()["code"] == "READINESS_RESTRICTED"
    assert foreign_response.status_code == 409
    assert foreign_response.json()["code"] == "READINESS_RESTRICTED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_structural_intents_reject_nonpaper_environment(client):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        credential.environment = "restricted_live"
        deployment.environment = "restricted_live"
        deployment.mode = "restricted_live"
        session.add_all([credential, deployment])
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-live-denied"),
        json=_intent_payload(),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "ENVIRONMENT_DENIED"
    assert response.json()["details"] == {"required_environment": "paper"}
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_restricted_live_runtime_cannot_run_automated_readiness_intent(client):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        credential.environment = "restricted_live"
        deployment.environment = "restricted_live"
        deployment.mode = "restricted_live"
        session.add_all([credential, deployment])
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("readiness-live-denied"),
        json=_intent_payload(
            notional_usd="1",
            readiness_run_id=client.seeded["readiness_run_id"],
        ),
    )

    assert response.status_code == 409
    assert response.json()["code"] == "READINESS_RESTRICTED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []


def test_public_intent_projection_always_excludes_readiness_rows(client):
    from app.v1 import runtime_telemetry

    ordinary = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-public-projection"),
        json=_intent_payload(client_intent_id="public-projection"),
    )
    readiness = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-readiness-projection"),
        json=_intent_payload(
            client_intent_id="readiness-projection",
            notional_usd="1",
            readiness_run_id=client.seeded["readiness_run_id"],
        ),
    )
    assert ordinary.status_code == 201
    assert readiness.status_code == 201

    with Session(client.engine) as session:
        visible = session.exec(runtime_telemetry.public_trade_intents_statement()).all()
        assert [intent.id for intent in visible] == [ordinary.json()["id"]]


def test_readiness_cleanup_cancels_in_place_and_retains_evidence_references(client):
    from app.v1 import runtime_telemetry

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("intent-readiness-cleanup"),
        json=_intent_payload(
            client_intent_id="readiness-cleanup",
            notional_usd="1",
            readiness_run_id=client.seeded["readiness_run_id"],
        ),
    )
    assert response.status_code == 201
    intent_id = response.json()["id"]

    with Session(client.engine) as session:
        first = runtime_telemetry.cleanup_readiness_intents(
            session, client.seeded["readiness_run_id"]
        )
        second = runtime_telemetry.cleanup_readiness_intents(
            session, client.seeded["readiness_run_id"]
        )
        session.commit()

        intent = session.get(TradeIntent, intent_id)
        claim = session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.resource_type == "trade_intent",
                IdempotencyRecord.resource_id == str(intent_id),
            )
        ).one()
        assert first == second == [intent_id]
        assert intent.status == "cancelled"
        assert intent.processed_at is not None
        assert intent.readiness_run_id == client.seeded["readiness_run_id"]
        assert intent.is_readiness_test is True
        assert claim.status == "completed"
