"""Launchpad API: ownership, immutability, and the approval gate.

Ownership is tested against a *second* wallet rather than an anonymous caller,
because the interesting failure is one authenticated user reaching another's
agent — not a missing token.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.database import get_session
from app.main import app
from app.models import (
    AgentDeployment, AgentMetricSnapshot, AgentRoute, AgentRouteVersion, Market, MarketSnapshot,
    StrategyAgent, UserSession, Venue, utcnow,
)
from app.services.auth import _hash

OWNER = "0x" + "a" * 40
STRANGER = "0x" + "b" * 40
OWNER_TOKEN = "owner-token"
STRANGER_TOKEN = "stranger-token"


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    expires = datetime.now(timezone.utc) + timedelta(hours=8)
    with Session(engine) as session:
        for address, token in ((OWNER, OWNER_TOKEN), (STRANGER, STRANGER_TOKEN)):
            session.add(UserSession(
                address=address, token_hash=_hash(token),
                scopes="account:read,account:trade", expires_at=expires,
            ))
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add(venue)
        session.commit()
        session.refresh(venue)
        market = Market(venue_id=venue.id, symbol="ETH-USD", base_asset="ETH")
        session.add(market)
        session.commit()
        session.refresh(market)
        start, price = datetime(2026, 1, 1, tzinfo=timezone.utc), 3000.0
        for i in range(600):
            price *= 1 + 0.004 * math.sin(i / 9.0) + 0.0006
            session.add(MarketSnapshot(
                market_id=market.id, timestamp=start + timedelta(hours=i), mark_price=price,
                funding_rate=0.0001, open_interest=1e7 * (1 + 0.05 * math.sin(i / 11.0)),
            ))
        session.commit()

    # The launchpad's background work opens its own sessions against the module
    # engine, so it must be pointed at this in-memory database too.
    import app.database as database
    import app.api.routes_launchpad as launchpad
    import app.services.route_generator as generator

    original = database.engine
    database.engine = engine
    launchpad.engine = engine
    generator_engine = getattr(generator, "engine", None)

    def _session_override():
        with Session(engine) as session:
            yield session

    # The rate-limit window is process-global and keyed by client IP + path, so
    # it accumulates across every test in this module. Cleared per test, or the
    # later ones 429 for reasons that have nothing to do with what they assert.
    import app.main as main_module
    main_module._mutation_windows.clear()

    app.dependency_overrides[get_session] = _session_override
    # Deliberately not `with TestClient(app)`: the context-manager form runs the
    # app lifespan, which starts the collector and wallet loops and makes real
    # network calls. The rest of the suite avoids it for the same reason.
    test_client = TestClient(app)
    test_client.engine = engine
    yield test_client
    app.dependency_overrides.clear()
    database.engine = original
    launchpad.engine = original
    if generator_engine is not None:
        generator.engine = generator_engine


def auth(token: str = OWNER_TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def make_agent(client, goal: str = "Trade ETH momentum on Hyperliquid.") -> dict:
    response = client.post(
        "/launchpad/agents", headers=auth(),
        json={"goal_text": goal, "controls": {"max_leverage": 2.0, "per_trade_fraction": 0.02}},
    )
    assert response.status_code == 200, response.text
    return response.json()


def usable_route(client, agent_id: int) -> dict:
    routes = client.post(
        f"/launchpad/agents/{agent_id}/routes/generate", headers=auth(), json={"count": 3}
    ).json()
    candidates = [r for r in routes if r["validation_status"] != "invalid"]
    assert candidates, "no route passed validation against the seeded market"
    return candidates[0]


# ---- Creation and interpretation --------------------------------------------


def test_create_agent_interprets_the_goal(client):
    agent = make_agent(client)
    assert agent["status"] == "profiling"
    assert agent["goal_text"].startswith("Trade ETH momentum")
    assert agent["profile"] is not None
    # Without a provider the profile must say so rather than imply understanding.
    assert any("no model provider" in text.lower() for text in agent["profile"]["limitations"])


def test_empty_goal_is_rejected(client):
    response = client.post("/launchpad/agents", headers=auth(), json={"goal_text": "   "})
    assert response.status_code == 422 or response.status_code == 400


# ---- Ownership ---------------------------------------------------------------


def test_a_stranger_cannot_read_another_agent(client):
    agent = make_agent(client)
    response = client.get(f"/launchpad/agents/{agent['id']}", headers=auth(STRANGER_TOKEN))
    # 404, not 403: a 403 would confirm the id exists and allow enumeration.
    assert response.status_code == 404


def test_a_stranger_cannot_list_another_agent(client):
    make_agent(client)
    assert client.get("/launchpad/agents", headers=auth(STRANGER_TOKEN)).json() == []


def test_launched_agents_appear_in_the_public_explore_market(client):
    agent = make_agent(client)
    with Session(client.engine) as session:
        record = session.get(StrategyAgent, agent["id"])
        assert record is not None
        record.visibility = "public"
        record.published_at = utcnow()
        session.add(record)
        deployment = AgentDeployment(
            agent_id=agent["id"], route_version_id=0, spec_hash="a" * 64,
            owner_address=OWNER, idempotency_key="public-market-test",
            mode="restricted_live", status="running", starting_equity_usd=10_000,
            equity_usd=10_250, peak_equity_usd=10_300,
        )
        session.add(deployment)
        session.commit()
        session.refresh(deployment)
        session.add(AgentMetricSnapshot(
            deployment_id=deployment.id, equity_usd=10_250,
            net_return_pct=0.025, max_drawdown_pct=0.011,
            trade_count=7, win_rate=0.6, paper=True,
        ))
        session.commit()

    response = client.get("/launchpad/explore")
    assert response.status_code == 200
    row = response.json()[0]
    assert row["id"] == agent["id"]
    assert row["mode"] == "restricted_live"
    assert row["equity_usd"] == 10_250
    assert row["net_return_pct"] == 0.025
    assert row["trade_count"] == 7
    assert row["owner_label"].startswith("0xaaaa")
    assert "Cache-Control" in response.headers


def test_explore_filters_visibility_and_publication_before_applying_limit(client):
    """Private/unlisted running runtimes cannot crowd an older public row out."""
    with Session(client.engine) as session:
        created = utcnow()
        for index in range(5):
            is_public = index == 0
            agent = StrategyAgent(
                owner_address=OWNER,
                name=f"explore-boundary-{index}",
                slug=f"explore-boundary-{index}",
                status="paper",
                visibility="public" if is_public else ("unlisted" if index % 2 else "private"),
                published_at=created if is_public else (created if index == 3 else None),
                created_at=created + timedelta(seconds=index),
            )
            session.add(agent)
            session.flush()
            session.add(
                AgentDeployment(
                    agent_id=agent.id,
                    route_version_id=0,
                    spec_hash=str(index) * 64,
                    owner_address=OWNER,
                    idempotency_key=f"explore-boundary-{index}",
                    mode="restricted_live",
                    status="running",
                    created_at=created + timedelta(seconds=index),
                )
            )
        session.commit()

    response = client.get("/launchpad/explore?limit=1")

    assert response.status_code == 200
    assert [row["name"] for row in response.json()] == ["explore-boundary-0"]


def test_a_stranger_cannot_mutate_another_agent(client):
    agent = make_agent(client)
    for method, path, payload in (
        ("post", f"/launchpad/agents/{agent['id']}/messages", {"content": "hi"}),
        ("post", f"/launchpad/agents/{agent['id']}/routes/generate", {"count": 3}),
        ("post", f"/launchpad/agents/{agent['id']}/sources", {"source_type": "text", "value": "x"}),
        ("delete", f"/launchpad/agents/{agent['id']}", None),
    ):
        call = getattr(client, method)
        response = call(path, headers=auth(STRANGER_TOKEN), **({"json": payload} if payload else {}))
        assert response.status_code == 404, f"{method} {path} leaked to a stranger"


def test_unauthenticated_requests_are_rejected(client):
    agent = make_agent(client)
    assert client.get(f"/launchpad/agents/{agent['id']}").status_code == 401


# ---- Sources -----------------------------------------------------------------


def test_source_ingestion_records_provenance(client):
    agent = make_agent(client)
    response = client.post(
        f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
        json={"source_type": "text", "value": "ETH looks strong into the quarter.", "title": "note"},
    )
    assert response.status_code == 200
    source = response.json()
    assert source["content_hash"] and source["retrieved_at"]
    assert source["parse_status"] == "ok"


def test_readding_a_source_does_not_duplicate_it(client):
    agent = make_agent(client)
    payload = {"source_type": "text", "value": "same note", "title": "n"}
    first = client.post(f"/launchpad/agents/{agent['id']}/sources", headers=auth(), json=payload).json()
    second = client.post(f"/launchpad/agents/{agent['id']}/sources", headers=auth(), json=payload).json()
    assert first["id"] == second["id"]
    assert len(client.get(f"/launchpad/agents/{agent['id']}/sources", headers=auth()).json()) == 1


def test_private_address_urls_are_refused(client):
    agent = make_agent(client)
    for url in ("http://127.0.0.1/admin", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd"):
        response = client.post(
            f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
            json={"source_type": "url", "value": url},
        )
        assert response.status_code == 400, f"{url} was not refused"


# ---- Routes ------------------------------------------------------------------


def test_generate_produces_distinct_routes(client):
    agent = make_agent(client)
    routes = client.post(
        f"/launchpad/agents/{agent['id']}/routes/generate", headers=auth(), json={"count": 3}
    ).json()
    assert len(routes) == 3
    # Genuinely different methods, not three phrasings of one — different specs
    # hash differently.
    assert len({r["spec_hash"] for r in routes}) == 3
    assert len({r["thesis"] for r in routes}) == 3


def test_routes_carry_a_validation_verdict(client):
    agent = make_agent(client)
    routes = client.post(
        f"/launchpad/agents/{agent['id']}/routes/generate", headers=auth(), json={"count": 3}
    ).json()
    for route in routes:
        assert route["validation_status"] in {"valid", "approximated", "invalid"}
        assert "issues" in route["validation"]


def test_wallet_routes_are_invalid_without_tracked_wallets(client):
    """A route reading wallet signals cannot be valid when no wallets are tracked.

    It would compile and then never fire, which looks like a strategy that found
    no opportunities rather than one that could never work.
    """
    agent = make_agent(client)
    routes = client.post(
        f"/launchpad/agents/{agent['id']}/routes/generate", headers=auth(), json={"count": 3}
    ).json()
    wallet_routes = [
        r for r in routes
        if any(d["source"] == "wallet_positions" for d in r["spec"]["data_requirements"])
    ]
    assert wallet_routes, "expected at least one wallet-dependent template"
    for route in wallet_routes:
        codes = {issue["code"] for issue in route["validation"]["issues"]}
        assert "no_tracked_wallets" in codes
        assert route["validation_status"] == "invalid"


# ---- Testing and approval ----------------------------------------------------


def test_historical_test_reports_costs_and_coverage(client):
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    result = client.post(
        f"/launchpad/routes/{route['id']}/tests", headers=auth(), json={"test_type": "historical"}
    ).json()
    assert result["status"] == "complete"
    assert result["test_type"] == "historical"
    assert result["cost_model"]
    assert 0.0 <= result["data_coverage"] <= 1.0
    assert 0.0 <= result["test_confidence"] <= 1.0


def test_replay_test_is_labelled_distinctly(client):
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    result = client.post(
        f"/launchpad/routes/{route['id']}/tests", headers=auth(), json={"test_type": "replay"}
    ).json()
    assert result["test_type"] == "replay"


def test_forward_paper_is_not_accepted_here(client):
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    response = client.post(
        f"/launchpad/routes/{route['id']}/tests", headers=auth(),
        json={"test_type": "forward_paper"},
    )
    assert response.status_code == 422  # belongs to the runtime, not this endpoint


def test_a_route_cannot_be_approved_before_it_is_tested(client):
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    response = client.post(f"/launchpad/routes/{route['id']}/approve", headers=auth())
    assert response.status_code == 400
    assert "test" in response.json()["detail"].lower()


def test_an_invalid_route_cannot_be_approved(client):
    agent = make_agent(client)
    routes = client.post(
        f"/launchpad/agents/{agent['id']}/routes/generate", headers=auth(), json={"count": 3}
    ).json()
    invalid = [r for r in routes if r["validation_status"] == "invalid"]
    assert invalid
    response = client.post(f"/launchpad/routes/{invalid[0]['id']}/approve", headers=auth())
    assert response.status_code == 400
    assert "validation" in response.json()["detail"].lower()


def test_approval_selects_one_route_and_rejects_the_rest(client):
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    client.post(f"/launchpad/routes/{route['id']}/tests", headers=auth(), json={"test_type": "historical"})
    approved = client.post(f"/launchpad/routes/{route['id']}/approve", headers=auth()).json()
    assert approved["status"] == "selected"
    assert approved["approved_at"]

    detail = client.get(f"/launchpad/agents/{agent['id']}", headers=auth()).json()
    assert detail["status"] == "ready"
    statuses = sorted(r["status"] for r in detail["routes"])
    assert statuses.count("selected") == 1
    assert statuses.count("rejected") == len(detail["routes"]) - 1


def test_approved_version_is_immutable(client):
    """The approved spec bytes must not change after approval.

    A deployment names a version hash; if that version could be edited, the
    agent would be running rules nobody approved.
    """
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    client.post(f"/launchpad/routes/{route['id']}/tests", headers=auth(), json={"test_type": "historical"})
    approved = client.post(f"/launchpad/routes/{route['id']}/approve", headers=auth()).json()

    with Session(client.engine) as session:
        version = session.get(AgentRouteVersion, approved["version_id"])
        stored = json.loads(version.spec_json)
        from app.schemas.strategy_spec import StrategySpec
        from app.services.strategy_compiler import spec_hash

        assert spec_hash(StrategySpec.model_validate(stored)) == version.spec_hash
        assert session.get(StrategyAgent, agent["id"]).approved_route_version_id == version.id


def test_revision_without_a_provider_is_refused_rather_than_faked(client):
    """Recording a revision that did not happen would be worse than refusing.

    The user would believe their instruction was applied to a spec that is in
    fact byte-identical.
    """
    agent = make_agent(client)
    route = usable_route(client, agent["id"])
    before = client.get(f"/launchpad/agents/{agent['id']}/routes", headers=auth()).json()
    response = client.post(
        f"/launchpad/routes/{route['id']}/revise", headers=auth(),
        json={"instruction": "make it more conservative"},
    )
    assert response.status_code == 503
    after = client.get(f"/launchpad/agents/{agent['id']}/routes", headers=auth()).json()
    assert [r["spec_hash"] for r in before] == [r["spec_hash"] for r in after]


# ---- Conversation ------------------------------------------------------------


def test_conversation_is_server_backed_and_resumable(client):
    agent = make_agent(client)
    messages = client.get(f"/launchpad/agents/{agent['id']}/messages", headers=auth()).json()
    assert messages[0]["role"] == "user"
    assert any(m["action"] == "profile_updated" for m in messages)


def test_a_repeated_client_message_id_does_not_duplicate(client):
    agent = make_agent(client)
    payload = {"content": "only ETH please", "client_message_id": "abc-123"}
    client.post(f"/launchpad/agents/{agent['id']}/messages", headers=auth(), json=payload)
    client.post(f"/launchpad/agents/{agent['id']}/messages", headers=auth(), json=payload)
    messages = client.get(f"/launchpad/agents/{agent['id']}/messages", headers=auth()).json()
    assert sum(1 for m in messages if m["content"] == "only ETH please") == 1


def test_archive_hides_the_agent_without_destroying_it(client):
    agent = make_agent(client)
    assert client.delete(f"/launchpad/agents/{agent['id']}", headers=auth()).status_code == 200
    assert client.get(f"/launchpad/agents/{agent['id']}", headers=auth()).status_code == 404
    with Session(client.engine) as session:
        assert session.get(StrategyAgent, agent["id"]) is not None


# ---- Stream tickets ---------------------------------------------------------
#
# The session token used to ride in the SSE URL, where it reached access logs,
# proxy telemetry and browser history — a long-lived, fully-privileged
# credential in three places that retain it. These tests pin the properties that
# make a ticket a safe thing to put there instead.


def test_stream_rejects_the_session_token(client):
    """The old scheme must not still work."""
    agent = make_agent(client)
    response = client.get(
        f"/launchpad/agents/{agent['id']}/stream?token={OWNER_TOKEN}", headers=auth()
    )
    assert response.status_code == 422, "the token query parameter should no longer exist"


def test_ticket_works_once(client):
    """Single use: a replay from a log finds it already spent."""
    from app.models import StreamTicket
    from app.services.auth import _hash

    agent = make_agent(client)
    minted = client.post(f"/launchpad/agents/{agent['id']}/stream-ticket", headers=auth())
    assert minted.status_code == 200
    ticket = minted.json()["ticket"]

    with Session(client.engine) as session:
        row = session.exec(
            select(StreamTicket).where(StreamTicket.ticket_hash == _hash(ticket))
        ).first()
        assert row is not None, "the ticket should be recorded"
        assert row.used_at is None

        # Simulate the stream consuming it, rather than opening a real SSE
        # connection (which would block this test forever).
        row.used_at = utcnow()
        session.add(row)
        session.commit()

    replay = client.get(f"/launchpad/agents/{agent['id']}/stream?ticket={ticket}")
    assert replay.status_code == 401


def test_only_the_hash_is_stored(client):
    """A database dump must not yield working credentials."""
    from app.models import StreamTicket

    agent = make_agent(client)
    ticket = client.post(
        f"/launchpad/agents/{agent['id']}/stream-ticket", headers=auth()
    ).json()["ticket"]

    with Session(client.engine) as session:
        rows = session.exec(select(StreamTicket)).all()
        assert rows
        assert all(ticket not in (r.ticket_hash or "") for r in rows)


def test_expired_ticket_is_refused(client):
    from app.models import StreamTicket
    from app.services.auth import _hash

    agent = make_agent(client)
    ticket = client.post(
        f"/launchpad/agents/{agent['id']}/stream-ticket", headers=auth()
    ).json()["ticket"]

    with Session(client.engine) as session:
        row = session.exec(
            select(StreamTicket).where(StreamTicket.ticket_hash == _hash(ticket))
        ).first()
        row.expires_at = utcnow() - timedelta(seconds=1)
        session.add(row)
        session.commit()

    assert client.get(
        f"/launchpad/agents/{agent['id']}/stream?ticket={ticket}"
    ).status_code == 401


def test_ticket_is_scoped_to_one_agent(client):
    """A ticket for agent A must not open agent B's stream."""
    first = make_agent(client)
    second = make_agent(client, goal="A different goal for a second agent.")
    ticket = client.post(
        f"/launchpad/agents/{first['id']}/stream-ticket", headers=auth()
    ).json()["ticket"]

    assert client.get(
        f"/launchpad/agents/{second['id']}/stream?ticket={ticket}"
    ).status_code == 401


def test_minting_requires_owning_the_agent(client):
    agent = make_agent(client)
    response = client.post(
        f"/launchpad/agents/{agent['id']}/stream-ticket", headers=auth(STRANGER_TOKEN)
    )
    assert response.status_code == 404


def test_garbage_ticket_is_refused(client):
    # No agent needed: the ticket is validated before ownership, and creating
    # one would spend this module's shared mutation rate limit for nothing.
    assert client.get(
        "/launchpad/agents/1/stream?ticket=not-a-real-ticket"
    ).status_code == 401


# ---- Source refresh ----------------------------------------------------------
#
# Without this an attached link was a permanent snapshot: an agent citing a page
# that had since been rewritten would show the old text with a current retrieval
# time. The property that matters most is that refreshing never rewrites a
# record a past decision already cites.


def _stub_fetch(monkeypatch, text_body: str, url: str = "https://example.com/a"):
    from app.services import source_ingestion

    async def fake(_url: str):
        return source_ingestion.ParsedSource(
            source_type="url",
            provider="example.com",
            title="Example",
            canonical_url=url,
            extracted_text=text_body,
            normalized={},
            parse_status="ok",
        )

    monkeypatch.setattr(source_ingestion, "fetch_url", fake)


def test_unchanged_content_updates_freshness_in_place(client, monkeypatch):
    agent = make_agent(client)
    _stub_fetch(monkeypatch, "the original text")
    added = client.post(
        f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
        json={"source_type": "url", "value": "https://example.com/a"},
    )
    assert added.status_code == 200, added.text
    source_id = added.json()["id"]

    refreshed = client.post(
        f"/launchpad/agents/{agent['id']}/sources/{source_id}/refresh", headers=auth()
    )
    assert refreshed.status_code == 200
    # Same evidence seen again: same record, not a duplicate.
    assert refreshed.json()["id"] == source_id


def test_changed_content_creates_a_new_record_and_supersedes_the_old(client, monkeypatch):
    """A decision already cites the old id; rewriting it would retroactively
    change what that decision claims it read."""
    from app.models import AgentSource

    agent = make_agent(client)
    _stub_fetch(monkeypatch, "the original text")
    original_id = client.post(
        f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
        json={"source_type": "url", "value": "https://example.com/a"},
    ).json()["id"]

    _stub_fetch(monkeypatch, "the page was rewritten entirely")
    refreshed = client.post(
        f"/launchpad/agents/{agent['id']}/sources/{original_id}/refresh", headers=auth()
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["id"] != original_id, "changed content must not overwrite"

    with Session(client.engine) as session:
        old = session.get(AgentSource, original_id)
        assert old is not None, "the cited record must survive"
        assert old.extracted_text == "the original text", "and keep its original text"
        assert old.freshness_status == "stale"
        assert "superseded" in old.parse_error


def test_a_dead_link_is_recorded_rather_than_raised(client, monkeypatch):
    """A link that started 404ing is decay the freshness indicator should show."""
    from app.services import source_ingestion

    agent = make_agent(client)
    _stub_fetch(monkeypatch, "still alive")
    source_id = client.post(
        f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
        json={"source_type": "url", "value": "https://example.com/a"},
    ).json()["id"]

    async def dead(_url: str):
        raise source_ingestion.IngestionError("404 Not Found")

    monkeypatch.setattr(source_ingestion, "fetch_url", dead)
    response = client.post(
        f"/launchpad/agents/{agent['id']}/sources/{source_id}/refresh", headers=auth()
    )
    assert response.status_code == 200
    assert response.json()["parse_status"] == "failed"


def test_only_url_sources_can_be_refreshed(client):
    agent = make_agent(client)
    added = client.post(
        f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
        json={"source_type": "text", "value": "a note I typed", "title": "note"},
    )
    source_id = added.json()["id"]
    response = client.post(
        f"/launchpad/agents/{agent['id']}/sources/{source_id}/refresh", headers=auth()
    )
    assert response.status_code == 400
    assert "snapshot" in response.json()["detail"]


def test_refreshing_someone_elses_source_is_refused(client, monkeypatch):
    agent = make_agent(client)
    _stub_fetch(monkeypatch, "mine")
    source_id = client.post(
        f"/launchpad/agents/{agent['id']}/sources", headers=auth(),
        json={"source_type": "url", "value": "https://example.com/a"},
    ).json()["id"]

    response = client.post(
        f"/launchpad/agents/{agent['id']}/sources/{source_id}/refresh",
        headers=auth(STRANGER_TOKEN),
    )
    assert response.status_code == 404
