"""Task 12: runtime lifecycle events streamed over SSE, redacted.

Task 11 (``app/v1/events.py``) and Task 10 (``app/v1/risk/state.py``) already
emit every ``runtime.*`` event this test pins; Phase 2 (``app/v1/sse.py``)
already carries any ``runtime.``-prefixed row to the owner's stream. What this
module proves is the *composition*: that a real, approved trade intent -- run
through the actual ``POST /v1/runtime/trade-intents`` endpoint -- produces its
whole event chain in order on the actual owner SSE stream (not just in the
``runtime_events`` table), and that a secret-shaped ``reason`` never reaches
that stream unredacted.

One real gap surfaced while writing this: ``emit_intent_received`` built a
payload with no ``reason`` field at all, so the intent's stated reason for
trading -- exactly the kind of free-text field an agent might paste a leaked
key into -- never reached the stream, redacted or not. It now carries
``reason`` through the same ``redact_bounded_details`` pipe every other field
goes through.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import (
    AgentDeployment,
    Market,
    MarketSnapshot,
    StrategyAgent,
    UserSession,
    Venue,
)
from app.services import queries
from app.services.auth import _hash
from app.v1 import events, sse
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    RuntimeEvent,
    TradeIntent,
    Vault,
    VaultRiskLimits,
)
from app.v1.runtime_auth import RuntimePrincipal


OWNER = "0x" + "d" * 40
OWNER_TOKEN = "task-twelve-owner-token"
SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]

# A string shaped exactly like ``credentials.KEY_PATTERN`` /
# ``redaction.py``'s second secret pattern: ``purp_(test|live)_<11>_<43>``.
_LEAKED_KEY = f"purp_test_{'a' * 11}_{'b' * 43}"


def _runtime_headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "2.0",
        "X-Purp-SDK-Version": "0.2.0",
        "X-Purp-Runtime-Version": "phase3-events-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _owner_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {OWNER_TOKEN}"}


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-events-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "phase 3 event stream check",
    }
    return payload | overrides


def _seed(engine) -> dict:
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            name="Phase 3 Events Cat",
            slug="phase3-events-cat",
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
            name="Phase 3 Events Vault",
            base_asset="USDC",
            mode="paper",
            status="active",
            net_asset_value=Decimal("100000"),
            cash_balance=Decimal("100000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("10"),
            max_order_notional=Decimal("1000"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="phase3-events-spec",
            owner_address=OWNER,
            idempotency_key="phase3-events-deployment",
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
                mark_price=100.0,
                volume_24h=100_000_000.0,
            )
        )
        session.add(
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=now + timedelta(hours=1),
            )
        )
        session.commit()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=SCOPES,
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        return {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "credential": generated.plaintext,
        }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-events-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 12)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module
    import app.v1.routes as v1_routes

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    monkeypatch.setattr(v1_routes, "engine", engine, raising=False)
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    value.runtime_headers = lambda key: _runtime_headers(seeded["credential"], key)
    yield value
    value.close()
    app.dependency_overrides.clear()


def _mint_ticket(client) -> str:
    response = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/stream-ticket",
        headers=_owner_headers() | {"Idempotency-Key": "phase3-events-ticket-0001"},
    )
    assert response.status_code == 200, response.text
    return response.json()["ticket"]


def _stream_event_rows(body: str) -> list[dict]:
    rows = []
    for line in body.splitlines():
        if line.startswith("data: "):
            rows.append(json.loads(line[len("data: "):]))
    return rows


# --- Step 1: ordered arrival of the trade lifecycle on the real SSE stream --


def test_approved_intent_streams_its_lifecycle_in_order(client, monkeypatch):
    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)
    ticket = _mint_ticket(client)

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("events-order-1"),
        json=_intent(),
    )
    assert response.status_code == 201, response.text

    stream = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}"
    )
    assert stream.status_code == 200, stream.text
    event_types = [row["event_type"] for row in _stream_event_rows(stream.text)]

    # The first three are a fixed, unconditional sequence.
    assert event_types[:3] == [
        "runtime.intent.received",
        "runtime.risk.approved",
        "runtime.order.submitted",
    ]
    # The paper adapter may fill fully or partially; either is a valid fourth
    # step, but one of the two must be present immediately after submission.
    assert event_types[3] in {"runtime.order.fill", "runtime.order.partial_fill"}
    # A fresh vault has no prior position, so the fifth step is an open (or, if
    # the adapter fills across more than one lot, a change) -- never a close.
    assert event_types[4] in {"runtime.position.opened", "runtime.position.changed"}
    assert "runtime.position.closed" not in event_types


def test_rejected_intent_streams_the_rejection_not_the_execution_chain(client, monkeypatch):
    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)
    with Session(client.engine) as session:
        limits = session.get(VaultRiskLimits, client.seeded["vault_id"])
        limits.max_order_notional = Decimal("50")
        session.add(limits)
        session.commit()
    ticket = _mint_ticket(client)

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("events-reject-1"),
        json=_intent(notional_usd="100"),
    )
    assert response.status_code == 422

    stream = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}"
    )
    event_types = [row["event_type"] for row in _stream_event_rows(stream.text)]
    assert event_types == ["runtime.intent.received", "runtime.risk.rejected"]


# --- Step 2: a secret-shaped reason is redacted on the stream, never leaked --


def test_leaked_key_in_intent_reason_is_redacted_on_the_stream(client, monkeypatch):
    """A ``reason`` that carries a Purp-key-shaped secret must never appear on
    the owner's SSE stream. Before this test's fix, ``runtime.intent.received``
    carried no ``reason`` field at all, so the assertion that the field is
    present *and* redacted (not merely absent) is what pins the real
    behaviour rather than an accidental non-leak.
    """
    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)
    ticket = _mint_ticket(client)

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("events-redact-1"),
        json=_intent(reason=f"leaked key inline: {_LEAKED_KEY} do not repeat this"),
    )
    assert response.status_code == 201, response.text

    stream = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}"
    )
    body = stream.text
    assert _LEAKED_KEY not in body
    assert "purp_test_" not in body

    rows = _stream_event_rows(body)
    received = next(row for row in rows if row["event_type"] == "runtime.intent.received")
    assert "reason" in received["payload"]
    assert "[REDACTED]" in received["payload"]["reason"]

    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        # Durable storage was already redacted upstream (trade_intents.py); the
        # stream assertion above is what proves the event-emission layer this
        # task owns carries that redaction through rather than re-exposing it.
        assert _LEAKED_KEY not in intent.reason


# --- Emitter-level unit test: events.py's own redaction, independent of the
# --- orchestration-level redaction that happens before an intent is ever
# --- handed to the emitter. This is what makes the redaction claim
# --- mutation-provable against events.py specifically. ---------------------


def test_emit_intent_received_redacts_a_raw_secret_reason(client):
    """Call the emitter directly with an *unredacted* secret in ``reason`` --
    bypassing ``trade_intents._persist_intent``'s own redaction entirely -- to
    prove ``events.emit_intent_received`` redacts on its own. Comment out the
    ``redact_bounded_details`` call inside ``events._emit`` and this test goes
    red; the integration test above cannot distinguish that regression from
    the orchestration's upstream redaction still doing the job.
    """
    seeded = client.seeded
    principal = RuntimePrincipal(
        credential_id=seeded["credential_id"],
        key_prefix="direct-emit",
        agent_id=seeded["agent_id"],
        deployment_id=seeded["deployment_id"],
        environment="paper",
        scopes=frozenset(SCOPES),
        agent_version_id=seeded["version_id"],
        agent_version_number=1,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="phase3-events-test/1.0",
    )
    raw_intent = TradeIntent(
        agent_id=seeded["agent_id"],
        agent_version_id=seeded["version_id"],
        deployment_id=seeded["deployment_id"],
        vault_id=seeded["vault_id"],
        client_intent_id="ci-emitter-direct",
        idempotency_key="emitter-direct-key",
        market="BTC-PERP",
        action="open",
        side="long",
        reason=f"raw unredacted: {_LEAKED_KEY} tail",
    )
    with Session(client.engine) as session:
        stored = events.emit_intent_received(
            session, principal, raw_intent, request_id="req-emitter-direct"
        )
        session.commit()
        assert _LEAKED_KEY not in json.dumps(stored.payload)
        assert "[REDACTED]" in stored.payload["reason"]


def test_sse_encoding_redacts_a_row_whose_payload_was_never_scrubbed(client):
    """Simulate a corrupt/legacy ``runtime_events`` row that somehow reached
    storage with a raw secret in its payload, and prove the SSE *encode* step
    -- ``sse._encode_event`` -- is still a backstop. Remove the
    ``redact_bounded_details`` call inside ``_encode_event`` and this test
    goes red even though storage-time redaction is untouched.
    """
    with Session(client.engine) as session:
        deployment = session.exec(select(AgentDeployment)).one()
        event = RuntimeEvent(
            agent_id=client.seeded["agent_id"],
            deployment_id=deployment.id,
            event_type="runtime.intent.received",
            message="synthetic row bypassing storage-time redaction",
            payload={"reason": f"never scrubbed: {_LEAKED_KEY} tail"},
        )
        session.add(event)
        session.commit()
        session.refresh(event)
        encoded = sse._encode_event(event)
    assert _LEAKED_KEY not in encoded
    assert "[REDACTED]" in encoded


# --- Scope item (1): every Phase 3 event type is carried by the SSE filter --


def test_every_phase3_event_type_is_carried_by_the_sse_filter():
    """``_event_name`` is the whole SSE authorization filter: an event type it
    maps to ``None`` never reaches the stream. Pin every Task 11 execution
    event and every Task 10 risk-state transition string as carried.
    """
    for event_type in events.EVENT_TYPES:
        assert sse._event_name(event_type) == "runtime", event_type

    # Task 10's close-only reasons build their event type as
    # ``runtime.risk.<reason>`` (see app/v1/risk/state.py: _emit_risk_event
    # and _REASON_PRECEDENCE). There is no literal ``runtime.risk.close_only``
    # string; each reason gets its own event type, all still ``runtime.``-
    # prefixed and therefore carried.
    for reason in ("paused", "daily_loss", "disconnected", "manual", "drawdown"):
        assert sse._event_name(f"runtime.risk.{reason}") == "runtime"
