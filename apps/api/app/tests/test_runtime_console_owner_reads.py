"""Runtime Console owner reads: recorded decisions, activity history, live mapping.

These tests pin the new owner-facing surface the Connected Agent Runtime Console
depends on:

* ``GET /v1/agents/{id}/decisions`` -- the agent's OWN recorded decision/reasoning
  log (``V1AgentDecision``), distinct from risk verdicts. Owner-scoped, newest
  first, cursor-paginated. Readiness-test decisions are excluded, but a decision
  with no linked intent is kept.
* ``GET /v1/agents/{id}/activity`` -- durable runtime activity (``RuntimeEvent``,
  the same rows the SSE stream emits). Owner-scoped, newest first. The raw event
  ``payload`` never crosses the owner boundary.
* ``GET /v1/agents/{id}`` now carries an owner-only ``live_agent_id`` forward
  pointer: the bound LiveAgent id for the managing owner, ``null`` when no binding
  exists, and ``null`` for a public viewer who does not manage the agent.

Every read follows the house convention: wallet-authenticated, owner-scoped, a
non-owner or unknown agent is ``404`` (never ``403``), and an unauthenticated or
non-session bearer is ``401``.
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent, UserSession
from app.services.auth import _hash
from app.trading.models.live_agent import LiveAgent
from app.v1.models import (
    AgentVersion,
    RuntimeEvent,
    TradeIntent,
    User,
    V1AgentDecision,
    Vault,
)


OWNER = "0x" + "a" * 40
STRANGER = "0x" + "b" * 40
OWNER_TOKEN = "console-owner-token"
STRANGER_TOKEN = "console-stranger-token"

_SEQ = itertools.count(1)


def _seed(engine) -> dict:
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        session.add_all([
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
        ])
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Console Cat",
            slug="console-cat",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1, activated_at=now)
        vault = Vault(
            agent_id=agent.id,
            name="Console Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            net_asset_value=Decimal("10000"),
            cash_balance=Decimal("10000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash="console-spec",
            owner_address=OWNER,
            idempotency_key="console-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all([agent, deployment])
        session.flush()
        session.commit()
        return {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
        }


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    yield value
    app.dependency_overrides.clear()


def owner_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {OWNER_TOKEN}"}


def stranger_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {STRANGER_TOKEN}"}


def make_agent(engine, *, owner: str = OWNER, visibility: str = "private", published: bool = False) -> int:
    now = datetime.now(timezone.utc)
    n = next(_SEQ)
    with Session(engine) as session:
        agent = StrategyAgent(
            owner_address=owner,
            owner_wallet_address=owner,
            name=f"Extra {n}",
            slug=f"extra-{n}",
            status="restricted_live",
            visibility=visibility,
            published_at=now if published else None,
        )
        session.add(agent)
        session.commit()
        session.refresh(agent)
        return agent.id


def bind_live_agent(engine, strategy_agent_id: int, *, environment: str = "testnet") -> int:
    with Session(engine) as session:
        row = LiveAgent(agent_id=strategy_agent_id, environment=environment)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row.id


def make_intent(engine, seeded, *, is_readiness_test: bool = False, **overrides) -> TradeIntent:
    n = next(_SEQ)
    with Session(engine) as session:
        values = dict(
            agent_id=seeded["agent_id"],
            agent_version_id=seeded["version_id"],
            deployment_id=seeded["deployment_id"],
            vault_id=seeded["vault_id"],
            client_intent_id=f"ci-{n}",
            idempotency_key=f"idem-{n}",
            market="BTC-PERP",
            side="long",
            action="open",
            order_type="market",
            requested_notional=Decimal("100"),
            reason="momentum",
            status="approved",
            is_readiness_test=is_readiness_test,
        )
        values.update(overrides)
        row = TradeIntent(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_decision(engine, agent_id: int, version_id: int, deployment_id: int, **overrides) -> V1AgentDecision:
    values = dict(
        agent_id=agent_id,
        agent_version_id=version_id,
        deployment_id=deployment_id,
        trade_intent_id=None,
        decision_type="open_position",
        summary="Open a long on BTC",
        reasoning="Trend is up on the 4h timeframe.",
        evidence=[{"signal": "ema_cross", "value": "bullish"}],
        confidence=Decimal("0.75"),
    )
    values.update(overrides)
    with Session(engine) as session:
        row = V1AgentDecision(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def make_event(engine, agent_id: int, deployment_id: int, event_type: str, **overrides) -> RuntimeEvent:
    values = dict(
        agent_id=agent_id,
        deployment_id=deployment_id,
        event_type=event_type,
        severity="info",
        message="ok",
        payload={"secretish": "should never surface", "size": 3},
    )
    values.update(overrides)
    with Session(engine) as session:
        row = RuntimeEvent(**values)
        session.add(row)
        session.commit()
        session.refresh(row)
        return row


def _seed_decisions_helper(client):
    s = client.seeded
    return lambda **kw: make_decision(client.engine, s["agent_id"], s["version_id"], s["deployment_id"], **kw)


# --- decisions: ownership + auth -------------------------------------------


def test_decisions_non_owner_gets_404(client):
    _seed_decisions_helper(client)()
    r = client.get(f"/v1/agents/{client.seeded['agent_id']}/decisions", headers=stranger_headers())
    assert r.status_code == 404, r.text


def test_decisions_unknown_agent_is_404(client):
    r = client.get("/v1/agents/999999/decisions", headers=owner_headers())
    assert r.status_code == 404, r.text


def test_decisions_unauthenticated_is_401(client):
    r = client.get(f"/v1/agents/{client.seeded['agent_id']}/decisions")
    assert r.status_code == 401, r.text


def test_decisions_non_session_bearer_is_401(client):
    # A runtime credential (or any non-UserSession bearer) is not an owner
    # session and must be rejected -- the owner console never uses runtime auth.
    r = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions",
        headers={"Authorization": "Bearer i_kLQf2ojds.not-a-real-session"},
    )
    assert r.status_code == 401, r.text


# --- decisions: content + readiness exclusion ------------------------------


def test_decisions_returns_persisted_fields_only(client):
    make = _seed_decisions_helper(client)
    decision = make()
    body = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions", headers=owner_headers()
    ).json()
    assert len(body["items"]) == 1
    row = body["items"][0]
    assert row["id"] == decision.id
    assert row["decision_type"] == "open_position"
    assert row["summary"] == "Open a long on BTC"
    assert row["reasoning"] == "Trend is up on the 4h timeframe."
    assert row["evidence"] == [{"signal": "ema_cross", "value": "bullish"}]
    assert isinstance(row["confidence"], str)
    assert Decimal(row["confidence"]) == Decimal("0.75")
    assert row["trade_intent_id"] is None


def test_decisions_exclude_readiness_but_keep_null_and_linked(client):
    make = _seed_decisions_helper(client)
    live_intent = make_intent(client.engine, client.seeded, is_readiness_test=False)
    readiness_intent = make_intent(client.engine, client.seeded, is_readiness_test=True)

    null_decision = make(trade_intent_id=None)
    linked_decision = make(trade_intent_id=live_intent.id)
    make(trade_intent_id=readiness_intent.id)  # excluded

    body = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions", headers=owner_headers()
    ).json()
    returned = {row["id"] for row in body["items"]}
    assert null_decision.id in returned
    assert linked_decision.id in returned
    assert len(body["items"]) == 2  # readiness one excluded


def test_decisions_newest_first_cursor_pagination(client):
    make = _seed_decisions_helper(client)
    d1 = make()
    d2 = make()
    d3 = make()

    page_one = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions?limit=2", headers=owner_headers()
    ).json()
    assert [row["id"] for row in page_one["items"]] == [d3.id, d2.id]
    assert page_one["next_cursor"] == d2.id

    page_two = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions?limit=2&cursor={page_one['next_cursor']}",
        headers=owner_headers(),
    ).json()
    assert [row["id"] for row in page_two["items"]] == [d1.id]
    assert page_two["next_cursor"] is None


def test_decisions_empty_state(client):
    body = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions", headers=owner_headers()
    ).json()
    assert body == {"items": [], "next_cursor": None}


def test_decisions_isolation_between_agents(client):
    make = _seed_decisions_helper(client)
    mine = make()
    other_id = make_agent(client.engine, owner=OWNER)
    make_decision(client.engine, other_id, client.seeded["version_id"], client.seeded["deployment_id"])

    body = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/decisions", headers=owner_headers()
    ).json()
    assert [row["id"] for row in body["items"]] == [mine.id]


# --- activity: ownership + payload isolation + ordering --------------------


def test_activity_non_owner_gets_404(client):
    make_event(client.engine, client.seeded["agent_id"], client.seeded["deployment_id"], "runtime.connected")
    r = client.get(f"/v1/agents/{client.seeded['agent_id']}/activity", headers=stranger_headers())
    assert r.status_code == 404, r.text


def test_activity_unauthenticated_is_401(client):
    r = client.get(f"/v1/agents/{client.seeded['agent_id']}/activity")
    assert r.status_code == 401, r.text


def test_activity_never_leaks_raw_payload(client):
    make_event(client.engine, client.seeded["agent_id"], client.seeded["deployment_id"], "runtime.connected")
    body = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/activity", headers=owner_headers()
    ).json()
    assert len(body["items"]) == 1
    row = body["items"][0]
    assert "payload" not in row
    assert "should never surface" not in str(row)
    assert row["event_type"] == "runtime.connected"
    assert row["severity"] == "info"


def test_activity_newest_first_cursor_pagination(client):
    a = client.seeded["agent_id"]
    d = client.seeded["deployment_id"]
    e1 = make_event(client.engine, a, d, "deployment.created")
    e2 = make_event(client.engine, a, d, "runtime.connected")
    e3 = make_event(client.engine, a, d, "runtime.heartbeat")

    page_one = client.get(f"/v1/agents/{a}/activity?limit=2", headers=owner_headers()).json()
    assert [row["id"] for row in page_one["items"]] == [e3.id, e2.id]
    assert page_one["next_cursor"] == e2.id

    page_two = client.get(
        f"/v1/agents/{a}/activity?limit=2&cursor={page_one['next_cursor']}", headers=owner_headers()
    ).json()
    assert [row["id"] for row in page_two["items"]] == [e1.id]
    assert page_two["next_cursor"] is None


def test_activity_empty_state(client):
    body = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/activity", headers=owner_headers()
    ).json()
    assert body == {"items": [], "next_cursor": None}


def test_activity_isolation_between_agents(client):
    a = client.seeded["agent_id"]
    d = client.seeded["deployment_id"]
    mine = make_event(client.engine, a, d, "runtime.connected")
    other_id = make_agent(client.engine, owner=OWNER)
    make_event(client.engine, other_id, d, "runtime.connected")

    body = client.get(f"/v1/agents/{a}/activity", headers=owner_headers()).json()
    assert [row["id"] for row in body["items"]] == [mine.id]


# --- AgentOut.live_agent_id mapping ----------------------------------------


def test_agent_out_live_agent_id_null_without_binding(client):
    body = client.get(f"/v1/agents/{client.seeded['agent_id']}", headers=owner_headers()).json()
    assert body["live_agent_id"] is None


def test_agent_out_live_agent_id_present_for_owner_with_binding(client):
    live_id = bind_live_agent(client.engine, client.seeded["agent_id"])
    body = client.get(f"/v1/agents/{client.seeded['agent_id']}", headers=owner_headers()).json()
    assert body["live_agent_id"] == live_id


def test_agent_out_live_agent_id_hidden_from_public_viewer(client):
    # A published public agent is readable by a stranger, but the owner-only
    # LiveAgent forward pointer must never be exposed to a non-managing viewer.
    public_id = make_agent(client.engine, owner=OWNER, visibility="public", published=True)
    bind_live_agent(client.engine, public_id)
    body = client.get(f"/v1/agents/{public_id}", headers=stranger_headers())
    assert body.status_code == 200, body.text
    assert body.json()["live_agent_id"] is None
