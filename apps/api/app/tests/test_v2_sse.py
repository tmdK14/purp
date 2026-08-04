from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent, StreamTicket, UserSession
from app.services.auth import _hash
from app.v1.models import RuntimeEvent


OWNER = "0x" + "b" * 40
STRANGER = "0x" + "c" * 40
TOKEN = "task-nine-sse-owner"
STRANGER_TOKEN = "task-nine-sse-stranger"


def auth(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'sse.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
        pool_size=2,
        max_overflow=0,
    )
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        first = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            name="SSE Cat",
            slug="sse-cat",
        )
        second = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            name="Other SSE Cat",
            slug="other-sse-cat",
        )
        session.add_all([first, second])
        session.flush()
        deployment = AgentDeployment(
            agent_id=first.id,
            route_version_id=1,
            spec_hash="sse-spec",
            owner_address=OWNER,
            idempotency_key="sse-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        session.add_all(
            [
                deployment,
                UserSession(
                    address=OWNER,
                    token_hash=_hash(TOKEN),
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
        session.flush()
        session.add_all(
            [
                RuntimeEvent(
                    agent_id=first.id,
                    deployment_id=deployment.id,
                    event_type="runtime.heartbeat",
                    message="healthy",
                    payload={"safe": True},
                ),
                RuntimeEvent(
                    agent_id=first.id,
                    deployment_id=deployment.id,
                    event_type="readiness.finalized",
                    message="passed",
                    payload={"historical_status": "passed"},
                ),
                RuntimeEvent(
                    agent_id=first.id,
                    deployment_id=deployment.id,
                    event_type="internal.unrelated",
                    message="must not stream",
                    payload={},
                ),
            ]
        )
        session.commit()
        seeded = {"agent_id": first.id, "other_agent_id": second.id}

    def override():
        with Session(engine) as session:
            yield session

    import app.api.routes_launchpad as launchpad
    import app.v1.routes as v1_routes

    original = launchpad.engine
    launchpad.engine = engine
    monkeypatch.setattr(v1_routes, "engine", engine, raising=False)
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    yield value
    value.close()
    app.dependency_overrides.clear()
    launchpad.engine = original


def mint(client, *, legacy: bool = False) -> str:
    prefix = "/launchpad" if legacy else "/v1"
    headers = auth()
    if not legacy:
        headers["Idempotency-Key"] = "stream-ticket-mint-0001"
    response = client.post(
        f"{prefix}/agents/{client.seeded['agent_id']}/stream-ticket", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()["ticket"]


def test_v1_ticket_is_hashed_agent_scoped_owner_only_and_single_use(client, monkeypatch):
    from app.v1 import sse

    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)
    ticket = mint(client)
    with Session(client.engine) as session:
        row = session.exec(select(StreamTicket)).one()
        assert ticket not in row.ticket_hash
        assert row.agent_id == client.seeded["agent_id"]
        assert row.address == OWNER
        assert row.used_at is None
    wrong_agent = client.get(
        f"/v1/agents/{client.seeded['other_agent_id']}/events?ticket={ticket}"
    )
    assert wrong_agent.status_code == 401
    opened = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}"
    )
    assert opened.status_code == 200
    replay = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}"
    )
    assert replay.status_code == 401


def test_v1_ticket_minting_requires_owner_read_scope(client):
    response = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/stream-ticket",
        headers=auth(STRANGER_TOKEN) | {"Idempotency-Key": "stream-ticket-stranger"},
    )
    assert response.status_code == 404


def test_ticket_consume_is_atomic_under_race(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.services.auth import Principal
    from app.v1.sse import consume_stream_ticket, mint_stream_ticket_record

    race_engine = create_engine(
        f"sqlite:///{tmp_path / 'ticket-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    SQLModel.metadata.create_all(
        race_engine, tables=[StrategyAgent.__table__, StreamTicket.__table__]
    )
    with Session(race_engine) as session:
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            name="Ticket Race Cat",
            slug="ticket-race-cat",
        )
        session.add(agent)
        session.commit()
        session.refresh(agent)
        agent_id = agent.id
        ticket = mint_stream_ticket_record(
            session,
            Principal(address=OWNER, scopes=frozenset({"account:read"})),
            agent_id,
        )
    start = Barrier(2)

    def consume():
        with Session(race_engine) as session:
            start.wait(timeout=5)
            try:
                return consume_stream_ticket(session, ticket, agent_id)
            except Exception as error:  # one contender must lose
                return f"{type(error).__name__}: {error}"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: consume(), range(2)))
    assert sum(not isinstance(item, str) for item in outcomes) == 1, outcomes


@pytest.mark.asyncio
async def test_event_generator_is_bounded_resumable_filtered_and_disconnect_safe(client, monkeypatch):
    from app.v1 import sse

    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)

    class Connected:
        async def is_disconnected(self):
            return False

    chunks = [
        chunk
        async for chunk in sse.stream_agent_events(
            Connected(), client.engine, client.seeded["agent_id"], last_event_id=0
        )
    ]
    rendered = "".join(chunks)
    assert "event: runtime" in rendered
    assert "event: readiness" in rendered
    assert "internal.unrelated" not in rendered
    assert rendered.count("event:") <= sse.V1_STREAM_BATCH_LIMIT

    ids = [
        int(line.removeprefix("id: "))
        for line in rendered.splitlines()
        if line.startswith("id: ")
    ]
    resumed = "".join(
        [
            chunk
            async for chunk in sse.stream_agent_events(
                Connected(), client.engine, client.seeded["agent_id"], last_event_id=max(ids)
            )
        ]
    )
    assert "event:" not in resumed

    class Disconnected:
        async def is_disconnected(self):
            return True

    assert [
        chunk
        async for chunk in sse.stream_agent_events(
            Disconnected(), client.engine, client.seeded["agent_id"], last_event_id=0
        )
    ] == []


@pytest.mark.asyncio
async def test_filtered_internal_events_cannot_starve_authorized_resume(client, monkeypatch):
    from app.v1 import sse

    with Session(client.engine) as session:
        deployment = session.exec(select(AgentDeployment)).one()
        for index in range(sse.V1_STREAM_BATCH_LIMIT * 2 + 5):
            session.add(
                RuntimeEvent(
                    agent_id=client.seeded["agent_id"],
                    deployment_id=deployment.id,
                    event_type="internal.unrelated",
                    message=f"internal-{index}",
                    payload={},
                )
            )
        session.add(
            RuntimeEvent(
                agent_id=client.seeded["agent_id"],
                deployment_id=deployment.id,
                event_type="runtime.heartbeat",
                message="authorized-tail",
                payload={},
            )
        )
        session.commit()

    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)

    class Connected:
        async def is_disconnected(self):
            return False

    rendered = "".join(
        [
            chunk
            async for chunk in sse.stream_agent_events(
                Connected(), client.engine, client.seeded["agent_id"], last_event_id=2
            )
        ]
    )
    assert "authorized-tail" in rendered
    assert "internal.unrelated" not in rendered


def test_v1_stream_accepts_bounded_last_event_id_and_never_wallet_token(client):
    ticket = mint(client)
    invalid_resume = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}&last_event_id=-1"
    )
    assert invalid_resume.status_code == 422
    token_query = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?token={TOKEN}"
    )
    assert token_query.status_code == 422


def test_legacy_ticket_routes_keep_their_contract_after_helper_extraction(client):
    ticket = mint(client, legacy=True)
    assert re.fullmatch(r"[0-9a-f]{64}", ticket)
    with Session(client.engine) as session:
        row = session.exec(select(StreamTicket)).one()
        row.used_at = datetime.now(timezone.utc)
        session.add(row)
        session.commit()
    replay = client.get(
        f"/launchpad/agents/{client.seeded['agent_id']}/stream?ticket={ticket}"
    )
    assert replay.status_code == 401


@pytest.mark.asyncio
async def test_v1_stream_returns_connection_while_open_and_after_cancellation(client):
    from app.v1.routes import v1_agent_events_endpoint

    ticket = mint(client)

    class Connected:
        async def is_disconnected(self):
            return False

    assert client.engine.pool.checkedout() == 0
    response = await v1_agent_events_endpoint(
        client.seeded["agent_id"],
        Connected(),
        ticket=ticket,
        last_event_id=0,
        resume_header=None,
        database_engine=client.engine,
    )
    assert client.engine.pool.checkedout() == 0

    body = response.body_iterator
    first_chunk = await anext(body)
    assert "event:" in first_chunk
    assert client.engine.pool.checkedout() == 0

    await body.aclose()
    assert client.engine.pool.checkedout() == 0
