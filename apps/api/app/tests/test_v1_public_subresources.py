"""Task A5: public agent sub-resources + downsampled performance series.

``GET /v1/public/agents/{id}/positions|trades|decisions|versions`` and
``GET /v1/public/vaults/{vault_id}/performance-series`` reuse the same
public-eligibility 404 guard as ``test_v1_public_agent_detail.py`` (not
archived, published, public, linked to a vault) and the same opaque
``encode_cursor``/``decode_cursor`` keyset machinery ``test_v1_public_explore.py``
exercises, just keyed on ``(created_at, id)`` instead of a ranked metric.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import StrategyAgent
from app.v1.models import (
    AgentVersion,
    Fill,
    NavSnapshot,
    Order,
    Position,
    RiskDecision,
    TradeIntent,
    User,
    V1AgentDecision,
    Vault,
)
from app.v1.money import mul, q

from app.tests.conftest import count_queries


# Anchored to the current hour (not a hardcoded calendar date) so the fixtures
# always sit inside the endpoint's real-time query window. The endpoint uses
# datetime.now(timezone.utc); a fixed past date made these tests fail once wall
# clock advanced past the range (a time-bomb). Hour-aligned to keep bucketing
# deterministic.
FIXED_NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
_counter = count(1)


# --- engine / client ----------------------------------------------------------


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def client(engine):
    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


# --- fixture builders -----------------------------------------------------------


def _make_agent(
    session,
    *,
    name,
    ticker,
    owner_address,
    status="restricted_live",
    visibility="public",
    published=True,
) -> StrategyAgent:
    n = next(_counter)
    agent = StrategyAgent(
        owner_address=owner_address,
        owner_wallet_address=owner_address,
        name=name,
        slug=f"{name.lower().replace(' ', '-')}-{n}",
        ticker=ticker,
        description=f"{name} description",
        avatar_url="https://example.test/avatar.png",
        status=status,
        visibility=visibility,
        published_at=FIXED_NOW - timedelta(days=180) if published else None,
        created_at=FIXED_NOW - timedelta(days=180) + timedelta(seconds=n),
    )
    session.add(agent)
    session.flush()
    return agent


def _make_vault(session, agent, *, created_at=None) -> Vault:
    vault = Vault(
        agent_id=agent.id,
        name=f"{agent.name} Vault",
        mode="restricted_live",
        status="active",
        capacity=q(Decimal("0")),
        cash_balance=q(Decimal("1000")),
        total_shares=q(Decimal("1000")),
        share_price=q(Decimal("1")),
        high_water_mark=q(Decimal("1")),
        performance_fee_bps=0,
        deposits_enabled=True,
        created_at=created_at or FIXED_NOW - timedelta(days=90),
        updated_at=FIXED_NOW,
    )
    session.add(vault)
    session.flush()
    agent.vault_id = vault.id
    session.add(agent)
    session.flush()
    return vault


def _deployment_version(session, agent):
    """An ``AgentVersion`` + a matching ``deployment_id`` for FK linkage.

    Only ``TradeIntent``/``V1AgentDecision`` need a real ``deployment_id``,
    and neither reads the deployment row itself here, so a bare int (never
    persisted as an ``AgentDeployment``) is enough -- there is no DB-level FK
    constraint from those tables to ``agent_deployments`` on SQLite in tests.
    """
    version = AgentVersion(agent_id=agent.id, version_number=next(_counter))
    session.add(version)
    session.flush()
    return version, next(_counter)


def _position(
    session, vault, agent, *, market="BTC-PERP", opened_at, status="open",
    liquidation_price=None, mark="105", entry="100",
) -> Position:
    row = Position(
        vault_id=vault.id,
        agent_id=agent.id,
        market=market,
        side="long",
        quantity=q(Decimal("10")),
        entry_price=q(Decimal(entry)),
        mark_price=q(Decimal(mark)),
        notional=q(mul(Decimal("10"), Decimal(mark))),
        leverage=q(Decimal("2")),
        unrealized_pnl=q(Decimal("50")),
        status=status,
        liquidation_price=q(Decimal(liquidation_price)) if liquidation_price is not None else None,
        opened_at=opened_at,
        updated_at=opened_at,
    )
    session.add(row)
    session.flush()
    return row


def _trade_intent(session, agent, vault, version, deployment_id, *, market="BTC-PERP", side="long",
                   notional="1000", created_at, is_readiness_test=False) -> TradeIntent:
    row = TradeIntent(
        agent_id=agent.id,
        agent_version_id=version.id,
        deployment_id=deployment_id,
        vault_id=vault.id,
        client_intent_id=f"intent-{next(_counter)}",
        idempotency_key=f"idem-{next(_counter)}",
        market=market,
        side=side,
        requested_notional=q(Decimal(notional)) if notional is not None else None,
        is_readiness_test=is_readiness_test,
        created_at=created_at,
    )
    session.add(row)
    session.flush()
    return row


def _order(session, agent, vault, intent, *, market="BTC-PERP", side="long") -> Order:
    row = Order(
        trade_intent_id=intent.id,
        vault_id=vault.id,
        agent_id=agent.id,
        market=market,
        side=side,
        order_type="market",
        quantity=q(Decimal("10")),
        filled_quantity=q(Decimal("10")),
        remaining_quantity=q(Decimal("0")),
        notional=q(Decimal("1000")),
        fees_paid=q(Decimal("1")),
        status="filled",
        updated_at=FIXED_NOW,
    )
    session.add(row)
    session.flush()
    return row


def _fill(session, order, *, quantity="10", price="100", fee="1", filled_at) -> Fill:
    row = Fill(
        order_id=order.id,
        venue_fill_id=f"fill-{next(_counter)}",
        quantity=q(Decimal(quantity)),
        price=q(Decimal(price)),
        notional=q(mul(Decimal(quantity), Decimal(price))),
        fee=q(Decimal(fee)),
        filled_at=filled_at,
        created_at=filled_at,
    )
    session.add(row)
    session.flush()
    return row


def _risk_decision(session, intent, *, decision="approved", reason_code="ok") -> RiskDecision:
    row = RiskDecision(
        trade_intent_id=intent.id,
        decision=decision,
        reason_code=reason_code,
        human_message="",
        created_at=intent.created_at,
    )
    session.add(row)
    session.flush()
    return row


def _decision(session, agent, version, deployment_id, *, trade_intent_id=None, summary="entry signal",
              evidence=None, confidence="0.8", created_at) -> V1AgentDecision:
    row = V1AgentDecision(
        agent_id=agent.id,
        agent_version_id=version.id,
        deployment_id=deployment_id,
        trade_intent_id=trade_intent_id,
        decision_type="entry",
        summary=summary,
        evidence=evidence or [{"kind": "price", "value": "100"}],
        confidence=q(Decimal(confidence)) if confidence is not None else None,
        created_at=created_at,
    )
    session.add(row)
    session.flush()
    return row


def _agent_version(session, agent, *, version_number, activated_at=None, changelog="") -> AgentVersion:
    row = AgentVersion(
        agent_id=agent.id,
        version_number=version_number,
        strategy_type="custom",
        strategy_config={"secret": "internal-only"},
        system_prompt="internal system prompt",
        changelog=changelog,
        activated_at=activated_at,
        created_at=FIXED_NOW - timedelta(days=version_number),
    )
    session.add(row)
    session.flush()
    return row


def _snapshot(session, vault, *, ts, price, status="complete") -> NavSnapshot:
    row = NavSnapshot(
        vault_id=vault.id,
        timestamp=ts,
        trigger="manual",
        status=status,
        cash_balance=q(vault.cash_balance),
        net_assets=q(Decimal(price) * q(vault.total_shares)),
        total_shares=q(vault.total_shares),
        share_price=q(Decimal(price)),
        high_water_mark=q(vault.high_water_mark),
        gross_exposure=q(Decimal("0")),
    )
    session.add(row)
    session.flush()
    return row


def _strip_request_id(body: dict) -> dict:
    return {k: v for k, v in body.items() if k != "request_id"}


# --- shared hidden-agent fixture for 404 parity -------------------------------


@pytest.fixture()
def hidden_world(engine):
    with Session(engine) as session:
        private_agent = _make_agent(
            session, name="Private", ticker="PRIV", owner_address="0x" + "07" * 20,
            visibility="private",
        )
        private_vault = _make_vault(session, private_agent)

        unpublished_agent = _make_agent(
            session, name="Unpub", ticker="UNPB", owner_address="0x" + "18" * 20,
            published=False,
        )
        unpublished_vault = _make_vault(session, unpublished_agent)

        archived_agent = _make_agent(
            session, name="Archived", ticker="ARCH", owner_address="0x" + "29" * 20,
            status="archived",
        )
        archived_vault = _make_vault(session, archived_agent)

        session.commit()
        return {
            "private": (private_agent.id, private_vault.id),
            "unpublished": (unpublished_agent.id, unpublished_vault.id),
            "archived": (archived_agent.id, archived_vault.id),
            "missing": (999999999, 999999999),
        }


@pytest.mark.parametrize(
    "path_tmpl",
    [
        "/v1/public/agents/{agent_id}/positions",
        "/v1/public/agents/{agent_id}/trades",
        "/v1/public/agents/{agent_id}/decisions",
        "/v1/public/agents/{agent_id}/versions",
    ],
)
def test_subresource_lists_404_parity(client, hidden_world, path_tmpl):
    bodies = []
    for key in ("private", "unpublished", "archived", "missing"):
        agent_id, _vault_id = hidden_world[key]
        response = client.get(path_tmpl.format(agent_id=agent_id))
        assert response.status_code == 404, (key, response.text)
        assert response.json()["code"] == "AGENT_NOT_FOUND"
        bodies.append(_strip_request_id(response.json()))
    first = bodies[0]
    for other in bodies[1:]:
        assert other == first


def test_performance_series_404_parity(client, hidden_world):
    bodies = []
    for key in ("private", "unpublished", "archived", "missing"):
        _agent_id, vault_id = hidden_world[key]
        response = client.get(f"/v1/public/vaults/{vault_id}/performance-series")
        assert response.status_code == 404, (key, response.text)
        assert response.json()["code"] == "AGENT_NOT_FOUND"
        bodies.append(_strip_request_id(response.json()))
    first = bodies[0]
    for other in bodies[1:]:
        assert other == first


# --- positions -----------------------------------------------------------------


@pytest.fixture()
def positions_world(engine):
    with Session(engine) as session:
        agent = _make_agent(session, name="Pos Bot", ticker="POSB", owner_address="0x" + "a1" * 20)
        vault = _make_vault(session, agent)
        _position(
            session, vault, agent, market="BTC-PERP",
            opened_at=FIXED_NOW - timedelta(hours=2), liquidation_price="80", mark="105",
        )
        _position(
            session, vault, agent, market="ETH-PERP",
            opened_at=FIXED_NOW - timedelta(hours=1), liquidation_price=None, mark="50",
        )
        # A closed position must never appear on the public feed.
        _position(
            session, vault, agent, market="SOL-PERP",
            opened_at=FIXED_NOW, status="closed",
        )
        session.commit()
        return agent.id


def test_positions_open_only_and_shape(client, positions_world):
    response = client.get(f"/v1/public/agents/{positions_world}/positions")
    assert response.status_code == 200, response.text
    body = response.json()
    markets = [p["market"] for p in body["items"]]
    assert markets == ["ETH-PERP", "BTC-PERP"]  # newest opened_at first
    assert "SOL-PERP" not in markets

    btc = next(p for p in body["items"] if p["market"] == "BTC-PERP")
    assert set(btc.keys()) == {
        "market", "side", "size", "entry_price", "mark_price",
        "unrealized_pnl", "leverage", "liquidation_distance_pct",
    }
    # abs(80 - 105) / 105
    assert Decimal(btc["liquidation_distance_pct"]) == q(Decimal("25") / Decimal("105"))

    eth = next(p for p in body["items"] if p["market"] == "ETH-PERP")
    assert eth["liquidation_distance_pct"] is None


def test_positions_pagination_cursor(client, positions_world):
    first = client.get(f"/v1/public/agents/{positions_world}/positions?limit=1").json()
    assert len(first["items"]) == 1
    assert first["next_cursor"] is not None

    second = client.get(
        f"/v1/public/agents/{positions_world}/positions?limit=1&cursor={first['next_cursor']}"
    ).json()
    assert len(second["items"]) == 1
    assert second["items"][0]["market"] != first["items"][0]["market"]
    assert second["next_cursor"] is None


def test_positions_pagination_cursor_ties_stable(client, engine):
    """Two positions sharing the exact same ``opened_at`` -- the keyset tie
    is broken by ``id DESC`` (`_created_at_keyset_predicate`), so paginating
    with ``limit=1`` must surface each exactly once, never a repeat or a
    silent skip."""
    with Session(engine) as session:
        agent = _make_agent(session, name="Tie Bot", ticker="TIEB", owner_address="0x" + "aa" * 20)
        vault = _make_vault(session, agent)
        tied_at = FIXED_NOW - timedelta(hours=1)
        first_row = _position(session, vault, agent, market="BTC-PERP", opened_at=tied_at)
        second_row = _position(session, vault, agent, market="ETH-PERP", opened_at=tied_at)
        session.commit()
        agent_id = agent.id
        first_id, second_id = first_row.id, second_row.id

    seen_markets = []
    cursor = None
    for _ in range(3):
        url = f"/v1/public/agents/{agent_id}/positions?limit=1"
        if cursor is not None:
            url += f"&cursor={cursor}"
        response = client.get(url)
        assert response.status_code == 200, response.text
        body = response.json()
        if not body["items"]:
            break
        seen_markets.append(body["items"][0]["market"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert seen_markets == ["ETH-PERP", "BTC-PERP"]  # higher id (second_row) first on the tie
    assert second_id > first_id


def test_positions_limit_bounds(client, positions_world):
    assert client.get(f"/v1/public/agents/{positions_world}/positions?limit=0").status_code == 422
    assert client.get(f"/v1/public/agents/{positions_world}/positions?limit=101").status_code == 422


def test_positions_query_count_is_bounded(client, positions_world, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get(f"/v1/public/agents/{positions_world}/positions")
    assert response.status_code == 200
    assert counter.total <= 3


# --- trades ----------------------------------------------------------------------


@pytest.fixture()
def trades_world(engine):
    with Session(engine) as session:
        agent = _make_agent(session, name="Trade Bot", ticker="TRDB", owner_address="0x" + "b2" * 20)
        vault = _make_vault(session, agent)
        version, deployment_id = _deployment_version(session, agent)

        real_intent = _trade_intent(
            session, agent, vault, version, deployment_id,
            created_at=FIXED_NOW - timedelta(hours=2),
        )
        real_order = _order(session, agent, vault, real_intent)
        _fill(session, real_order, filled_at=FIXED_NOW - timedelta(hours=2))
        _fill(session, real_order, filled_at=FIXED_NOW - timedelta(hours=1))

        readiness_intent = _trade_intent(
            session, agent, vault, version, deployment_id,
            created_at=FIXED_NOW, is_readiness_test=True,
        )
        readiness_order = _order(session, agent, vault, readiness_intent)
        _fill(session, readiness_order, filled_at=FIXED_NOW)

        session.commit()
        return agent.id


def test_trades_shape_and_excludes_readiness(client, trades_world):
    response = client.get(f"/v1/public/agents/{trades_world}/trades")
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["items"]) == 2
    first = body["items"][0]
    assert set(first.keys()) == {"market", "side", "size", "price", "fee", "executed_at"}
    # Newest fill first.
    assert body["items"][0]["executed_at"] > body["items"][1]["executed_at"]


def test_trades_pagination_cursor(client, trades_world):
    first = client.get(f"/v1/public/agents/{trades_world}/trades?limit=1").json()
    assert len(first["items"]) == 1
    assert first["next_cursor"] is not None
    second = client.get(
        f"/v1/public/agents/{trades_world}/trades?limit=1&cursor={first['next_cursor']}"
    ).json()
    assert len(second["items"]) == 1
    assert second["next_cursor"] is None


def test_trades_pagination_cursor_ties_stable(client, engine):
    """Two fills sharing the exact same ``created_at`` -- the keyset tie is
    broken by ``id DESC`` (`_created_at_keyset_predicate`), so paginating
    with ``limit=1`` must surface each exactly once, never a repeat or a
    silent skip."""
    with Session(engine) as session:
        agent = _make_agent(session, name="Tie Trade Bot", ticker="TTIE", owner_address="0x" + "bb" * 20)
        vault = _make_vault(session, agent)
        version, deployment_id = _deployment_version(session, agent)
        tied_at = FIXED_NOW - timedelta(hours=1)

        intent_a = _trade_intent(
            session, agent, vault, version, deployment_id, market="BTC-PERP",
            created_at=FIXED_NOW - timedelta(hours=2),
        )
        order_a = _order(session, agent, vault, intent_a, market="BTC-PERP")
        fill_a = _fill(session, order_a, filled_at=tied_at)

        intent_b = _trade_intent(
            session, agent, vault, version, deployment_id, market="ETH-PERP",
            created_at=FIXED_NOW - timedelta(hours=2),
        )
        order_b = _order(session, agent, vault, intent_b, market="ETH-PERP")
        fill_b = _fill(session, order_b, filled_at=tied_at)

        session.commit()
        agent_id = agent.id
        fill_a_id, fill_b_id = fill_a.id, fill_b.id

    seen_markets = []
    cursor = None
    for _ in range(3):
        url = f"/v1/public/agents/{agent_id}/trades?limit=1"
        if cursor is not None:
            url += f"&cursor={cursor}"
        response = client.get(url)
        assert response.status_code == 200, response.text
        body = response.json()
        if not body["items"]:
            break
        seen_markets.append(body["items"][0]["market"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert fill_b_id > fill_a_id
    assert seen_markets == ["ETH-PERP", "BTC-PERP"]  # higher id (fill_b) first on the tie


# --- decisions ---------------------------------------------------------------------


@pytest.fixture()
def decisions_world(engine):
    with Session(engine) as session:
        agent = _make_agent(session, name="Decision Bot", ticker="DECB", owner_address="0x" + "c3" * 20)
        vault = _make_vault(session, agent)
        version, deployment_id = _deployment_version(session, agent)

        approved_intent = _trade_intent(
            session, agent, vault, version, deployment_id,
            market="BTC-PERP", side="long", notional="1000",
            created_at=FIXED_NOW - timedelta(hours=3),
        )
        _risk_decision(session, approved_intent, decision="approved", reason_code="ok")
        _decision(
            session, agent, version, deployment_id,
            trade_intent_id=approved_intent.id, summary="entering long",
            evidence=[{"kind": "momentum", "score": 0.9}],
            created_at=FIXED_NOW - timedelta(hours=3),
        )

        rejected_intent = _trade_intent(
            session, agent, vault, version, deployment_id,
            market="ETH-PERP", side="short", notional="2000",
            created_at=FIXED_NOW - timedelta(hours=2),
        )
        _risk_decision(
            session, rejected_intent, decision="rejected", reason_code="max_leverage_exceeded"
        )
        _decision(
            session, agent, version, deployment_id,
            trade_intent_id=rejected_intent.id, summary="tried to short",
            created_at=FIXED_NOW - timedelta(hours=2),
        )

        _decision(
            session, agent, version, deployment_id,
            trade_intent_id=None, summary="no trade -- flat market",
            confidence=None,
            created_at=FIXED_NOW - timedelta(hours=1),
        )

        session.commit()
        return agent.id


def test_decisions_shape_and_joins(client, decisions_world):
    response = client.get(f"/v1/public/agents/{decisions_world}/decisions")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 3
    for item in items:
        assert item["source"] == "agent_reported"
        assert item["outcome_pnl"] is None
        assert isinstance(item["evidence"], list)
        assert all(isinstance(entry, str) for entry in item["evidence"])

    no_trade = next(i for i in items if i["summary"] == "no trade -- flat market")
    assert no_trade["intent"] is None
    assert no_trade["risk_outcome"] is None
    assert no_trade["rejection_reason_code"] is None
    assert no_trade["confidence"] is None

    approved = next(i for i in items if i["summary"] == "entering long")
    assert approved["intent"] == {"market": "BTC-PERP", "side": "long", "notional": "1000.000000000000000000"}
    assert approved["risk_outcome"] == "approved"
    assert approved["rejection_reason_code"] is None

    rejected = next(i for i in items if i["summary"] == "tried to short")
    assert rejected["intent"]["market"] == "ETH-PERP"
    assert rejected["risk_outcome"] == "rejected"
    assert rejected["rejection_reason_code"] == "max_leverage_exceeded"


def test_decisions_query_count_is_bounded(client, decisions_world, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get(f"/v1/public/agents/{decisions_world}/decisions")
    assert response.status_code == 200
    assert counter.total <= 5


def test_decisions_pagination_cursor(client, decisions_world):
    first = client.get(f"/v1/public/agents/{decisions_world}/decisions?limit=2").json()
    assert len(first["items"]) == 2
    assert first["next_cursor"] is not None
    second = client.get(
        f"/v1/public/agents/{decisions_world}/decisions?limit=2&cursor={first['next_cursor']}"
    ).json()
    assert len(second["items"]) == 1
    assert second["next_cursor"] is None


def test_decisions_excludes_readiness_probes(client, engine):
    """write_decision persists a decision row identically whether it's a live
    run or a readiness run -- the only signal is the linked trade intent's
    ``is_readiness_test`` flag. A structural paper probe from a readiness run
    must never surface on the public decisions feed as a real decision."""
    with Session(engine) as session:
        agent = _make_agent(
            session, name="Readiness Decision Bot", ticker="RDYB", owner_address="0x" + "f6" * 20
        )
        vault = _make_vault(session, agent)
        version, deployment_id = _deployment_version(session, agent)

        real_intent = _trade_intent(
            session, agent, vault, version, deployment_id,
            market="BTC-PERP", side="long", notional="1000",
            created_at=FIXED_NOW - timedelta(hours=2),
        )
        _risk_decision(session, real_intent, decision="approved", reason_code="ok")
        _decision(
            session, agent, version, deployment_id,
            trade_intent_id=real_intent.id, summary="real decision",
            created_at=FIXED_NOW - timedelta(hours=2),
        )

        readiness_intent = _trade_intent(
            session, agent, vault, version, deployment_id,
            market="ETH-PERP", side="short", notional="500",
            created_at=FIXED_NOW - timedelta(hours=1), is_readiness_test=True,
        )
        _risk_decision(session, readiness_intent, decision="approved", reason_code="ok")
        _decision(
            session, agent, version, deployment_id,
            trade_intent_id=readiness_intent.id, summary="readiness probe decision",
            created_at=FIXED_NOW - timedelta(hours=1),
        )

        session.commit()
        agent_id = agent.id

    response = client.get(f"/v1/public/agents/{agent_id}/decisions")
    assert response.status_code == 200, response.text
    summaries = [item["summary"] for item in response.json()["items"]]
    assert summaries == ["real decision"]
    assert "readiness probe decision" not in summaries


def test_trades_and_decisions_already_scoped_fills_via_readiness_intent_join(client, trades_world):
    """The trades endpoint's fill leak is prevented by joining through
    Order -> TradeIntent and filtering ``is_readiness_test``: a fill can only
    exist if it belongs to an order, and every order carries a
    trade_intent_id, so this join is exhaustive -- no fill can bypass it."""
    response = client.get(f"/v1/public/agents/{trades_world}/trades")
    assert response.status_code == 200, response.text
    # trades_world seeds one readiness fill alongside two real ones; only the
    # real ones may appear.
    assert len(response.json()["items"]) == 2


# --- versions ------------------------------------------------------------------


@pytest.fixture()
def versions_world(engine):
    with Session(engine) as session:
        agent = _make_agent(session, name="Version Bot", ticker="VERB", owner_address="0x" + "d4" * 20)
        _make_vault(session, agent)
        _agent_version(session, agent, version_number=1, activated_at=FIXED_NOW - timedelta(days=2), changelog="v1")
        _agent_version(session, agent, version_number=2, activated_at=FIXED_NOW - timedelta(days=1), changelog="v2 fixes")
        session.commit()
        return agent.id


def test_versions_shape_hides_internals(client, versions_world):
    response = client.get(f"/v1/public/agents/{versions_world}/versions")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 2
    for item in items:
        assert set(item.keys()) == {"version", "activated_at", "changelog"}
    versions = {item["version"] for item in items}
    assert versions == {1, 2}


# --- performance-series ------------------------------------------------------------


@pytest.fixture()
def series_world(engine):
    with Session(engine) as session:
        agent = _make_agent(session, name="Series Bot", ticker="SERB", owner_address="0x" + "e5" * 20)
        vault = _make_vault(session, agent, created_at=FIXED_NOW - timedelta(days=10))
        # Hourly snapshots for the last 3 hours, then a gap, then one 8h ago.
        _snapshot(session, vault, ts=FIXED_NOW, price="1.05")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(hours=1), price="1.04")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(hours=2), price="1.03")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(hours=8), price="1.00")
        session.commit()
        return vault.id


@pytest.fixture()
def freeze_now(monkeypatch):
    """Freeze the performance-series endpoint clock to FIXED_NOW.

    These tests seed NavSnapshot rows at FIXED_NOW but the endpoint reads the
    wall-clock `datetime.now(...)`; once real time drifts past the query window
    the seeded data ages out (a time-bomb). Freezing the endpoint's `datetime`
    to FIXED_NOW restores the author's intended deterministic condition and makes
    the tests clock-independent. (Plan 6A.1 Group 20 baseline-failure fix.)
    """
    import app.v1.public_routes as pr

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return FIXED_NOW.astimezone(tz) if tz is not None else FIXED_NOW.replace(tzinfo=None)

    monkeypatch.setattr(pr, "datetime", _FrozenDateTime)
    return FIXED_NOW


def test_performance_series_hourly_has_gap_points(client, series_world, freeze_now):
    response = client.get(
        f"/v1/public/vaults/{series_world}/performance-series?range=7d&interval=hour"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["interval"] == "hour"
    assert body["vault_id"] == series_world
    assert len(body["points"]) == 7 * 24 + 1

    statuses = {p["status"] for p in body["points"]}
    assert "unavailable" in statuses
    unavailable = [p for p in body["points"] if p["status"] == "unavailable"]
    assert all(p["share_price"] == "0.000000000000000000" for p in unavailable)

    complete = [p for p in body["points"] if p["status"] == "complete"]
    assert len(complete) == 4


def test_performance_series_forces_day_when_hour_would_exceed_cap(client, series_world):
    response = client.get(
        f"/v1/public/vaults/{series_world}/performance-series?range=90d&interval=hour"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["interval"] == "day"
    assert len(body["points"]) <= 400


def test_performance_series_all_range_hard_caps_at_400(client, engine):
    with Session(engine) as session:
        agent = _make_agent(session, name="Old Bot", ticker="OLDB", owner_address="0x" + "f6" * 20)
        vault = _make_vault(session, agent, created_at=FIXED_NOW - timedelta(days=800))
        _snapshot(session, vault, ts=FIXED_NOW, price="1.10")
        session.commit()
        vault_id = vault.id

    response = client.get(f"/v1/public/vaults/{vault_id}/performance-series?range=all&interval=hour")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["interval"] == "day"
    assert len(body["points"]) == 400


def test_performance_series_never_interpolates(client, engine, freeze_now):
    """A real NAV gap bucket stays 'unavailable' at zero, never forward-filled.

    The middle hour gets a snapshot recorded exactly the way
    ``record_snapshot`` (``apps/api/app/v1/vaults/nav.py``) persists a real
    unavailable NAV computation -- ``status="unavailable"``, share_price and
    net_assets pinned to zero -- sandwiched between two ordinary complete
    snapshots with distinct, easily-confused prices. A forward-fill bug has
    two possible failure shapes and this test must catch both:

    1. the gap keeps ``status="unavailable"`` but reports a neighbor's price
       (the narrow case the previous version of this test caught), and
    2. the gap gets relabeled ``status="complete"`` with a neighbor's price
       (silent interpolation with a swapped status -- what the docstring on
       the endpoint actually promises never happens, and what the previous
       assertion could not detect at all: an empty ``unavailable_prices`` set
       satisfied it).
    """
    with Session(engine) as session:
        agent = _make_agent(session, name="Gap Bot", ticker="GAPB", owner_address="0x" + "17" * 20)
        vault = _make_vault(session, agent, created_at=FIXED_NOW - timedelta(days=5))
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(hours=2), price="2.00")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(hours=1), price="0", status="unavailable")
        _snapshot(session, vault, ts=FIXED_NOW, price="3.00")
        session.commit()
        vault_id = vault.id

    body = client.get(
        f"/v1/public/vaults/{vault_id}/performance-series?range=7d&interval=hour"
    ).json()

    complete = [p for p in body["points"] if p["status"] == "complete"]
    unavailable = [p for p in body["points"] if p["status"] == "unavailable"]

    # Both recorded complete snapshots survive untouched, with their exact
    # original prices -- no relabeling, no substitution.
    complete_prices = {p["share_price"] for p in complete}
    assert complete_prices == {"2.000000000000000000", "3.000000000000000000"}
    assert len(complete) == 2

    # Every gap point -- the one real unavailable snapshot plus the true
    # empty hours elsewhere in the 7d window -- reports the zero sentinel,
    # never 2.00 or 3.00 carried forward from a neighbor.
    assert len(unavailable) > 0
    unavailable_prices = {p["share_price"] for p in unavailable}
    assert unavailable_prices == {"0.000000000000000000"}
    unavailable_net_assets = {p["net_assets"] for p in unavailable}
    assert unavailable_net_assets == {"0.000000000000000000"}


def test_performance_series_cap_boundary_exact(client, engine, monkeypatch):
    """Exactly 400 hourly buckets keeps hour interval; 401 forces day.

    Confirms the `> _PERFORMANCE_SERIES_CAP` comparison (not `>=`) at the
    downsample cap is inclusive of exactly 400 points. ``range=all`` lets the
    fixture control the bucket count via ``vault.created_at`` directly;
    ``datetime.now`` inside the endpoint is frozen so the boundary math is
    exact regardless of wall-clock time.
    """
    import app.v1.public_routes as public_routes_module

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return FIXED_NOW if tz is None else FIXED_NOW.astimezone(tz)

    monkeypatch.setattr(public_routes_module, "datetime", _FixedDatetime)

    with Session(engine) as session:
        agent_400 = _make_agent(session, name="Cap Bot 400", ticker="CAP4", owner_address="0x" + "c4" * 20)
        # 399 hours between (floored) start and (floored) now is 400
        # inclusive buckets -- the fencepost the cap comparison must allow.
        vault_400 = _make_vault(session, agent_400, created_at=FIXED_NOW - timedelta(hours=399))
        agent_401 = _make_agent(session, name="Cap Bot 401", ticker="CAP5", owner_address="0x" + "d5" * 20)
        vault_401 = _make_vault(session, agent_401, created_at=FIXED_NOW - timedelta(hours=400))
        session.commit()
        vault_400_id, vault_401_id = vault_400.id, vault_401.id

    at_cap = client.get(f"/v1/public/vaults/{vault_400_id}/performance-series?range=all&interval=hour")
    assert at_cap.status_code == 200, at_cap.text
    at_cap_body = at_cap.json()
    assert at_cap_body["interval"] == "hour"
    assert len(at_cap_body["points"]) == 400

    over_cap = client.get(f"/v1/public/vaults/{vault_401_id}/performance-series?range=all&interval=hour")
    assert over_cap.status_code == 200, over_cap.text
    over_cap_body = over_cap.json()
    assert over_cap_body["interval"] == "day"
    assert len(over_cap_body["points"]) <= 400


def test_performance_series_query_count_is_bounded(client, series_world, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get(
                f"/v1/public/vaults/{series_world}/performance-series?range=7d&interval=hour"
            )
    assert response.status_code == 200
    assert counter.total <= 3


def test_performance_series_bad_query_params_reject(client, series_world):
    assert client.get(
        f"/v1/public/vaults/{series_world}/performance-series?range=6d"
    ).status_code == 422
    assert client.get(
        f"/v1/public/vaults/{series_world}/performance-series?interval=minute"
    ).status_code == 422
