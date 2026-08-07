"""``GET /v1/public/agents/{agent_id}``: the public, unauthenticated agent detail.

Eligibility mirrors ``explore_agents_endpoint``'s exactly (not archived,
published, public, linked to a vault), so the fixture reuses the same
private/unpublished/archived seeding pattern as ``test_v1_public_explore.py``.
Unlike the list endpoint, NAV and performance are computed live -- fixtures
install a market cache row via ``monkeypatch`` the same way
``test_phase4_nav.py`` does, rather than driving the marketplace-metrics
precompute job.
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
from app.models import AgentDeployment, AgentProfileVersion, StrategyAgent
from app.services import queries
from app.v1.models import (
    AgentVersion,
    NavSnapshot,
    Position,
    User,
    Vault,
    VaultAccount,
    VaultRiskState,
)
from app.v1.money import mul, q

from app.tests.conftest import count_queries


FIXED_NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
_counter = count(1)


# --- market cache -----------------------------------------------------------


def _market_row(market="BTC-PERP", *, price="100") -> dict:
    return {
        "symbol": market,
        "market_id": f"paper:{market}",
        "venue_slug": "paper",
        "price": Decimal(price),
        "age_seconds": 0.0,
        "stale": False,
        "timestamp": FIXED_NOW,
        "orderbook_timestamp": FIXED_NOW,
        "orderbook_age_seconds": 0.0,
        "best_bid": Decimal(price) - Decimal("0.5"),
        "best_ask": Decimal(price) + Decimal("0.5"),
        "spread_bps": Decimal("1"),
        "volume_24h": Decimal("10000000"),
        "funding_rate": Decimal("0.0001"),
    }


def _install_market(monkeypatch, *rows: dict) -> None:
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


# --- engine / client ---------------------------------------------------------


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


# --- fixture builders --------------------------------------------------------


def _make_agent(
    session,
    *,
    name,
    ticker,
    owner_address,
    status="restricted_live",
    visibility="public",
    published=True,
    owner_user_id=None,
) -> StrategyAgent:
    n = next(_counter)
    agent = StrategyAgent(
        owner_address=owner_address,
        owner_wallet_address=owner_address,
        owner_user_id=owner_user_id,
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


def _make_vault(session, agent, *, cash, shares, capacity="0") -> Vault:
    vault = Vault(
        agent_id=agent.id,
        name=f"{agent.name} Vault",
        mode="restricted_live",
        status="active",
        capacity=q(Decimal(capacity)),
        cash_balance=q(Decimal(cash)),
        total_shares=q(Decimal(shares)),
        share_price=q(Decimal("1")),
        high_water_mark=q(Decimal("1")),
        performance_fee_bps=0,
        deposits_enabled=True,
        created_at=FIXED_NOW - timedelta(days=90),
        updated_at=FIXED_NOW,
    )
    session.add(vault)
    session.flush()
    agent.vault_id = vault.id
    session.add(agent)
    session.flush()
    return vault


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


def _profile(session, agent, trading_style) -> None:
    version = AgentProfileVersion(agent_id=agent.id, version=1, trading_style=trading_style)
    session.add(version)
    session.flush()
    agent.active_profile_version_id = version.id
    session.add(agent)
    session.flush()


def _deployment(session, agent, *, status, last_heartbeat_at=None) -> AgentDeployment:
    version = AgentVersion(agent_id=agent.id, version_number=next(_counter))
    session.add(version)
    session.flush()
    row = AgentDeployment(
        agent_id=agent.id,
        agent_version_id=version.id,
        mode="restricted_live",
        status=status,
        spec_hash=f"spec-{next(_counter)}",
        owner_address=agent.owner_address,
        idempotency_key=f"deploy-{next(_counter)}",
        last_heartbeat_at=last_heartbeat_at,
        created_at=FIXED_NOW - timedelta(days=1),
    )
    session.add(row)
    session.flush()
    return row


def _position(session, vault, agent, *, market="BTC-PERP", quantity="10", entry="100") -> Position:
    row = Position(
        vault_id=vault.id,
        agent_id=agent.id,
        market=market,
        side="long",
        quantity=q(Decimal(quantity)),
        entry_price=q(Decimal(entry)),
        mark_price=q(Decimal(entry)),
        notional=q(mul(Decimal(quantity), Decimal(entry))),
        status="open",
    )
    session.add(row)
    session.flush()
    return row


def _investor(session, vault, *, address, shares="10") -> None:
    user = User(wallet_address=address)
    session.add(user)
    session.flush()
    session.add(
        VaultAccount(vault_id=vault.id, user_id=user.id, share_balance=q(Decimal(shares)))
    )
    session.flush()


# --- happy path: full projection --------------------------------------------


@pytest.fixture()
def published_world(engine, monkeypatch):
    _install_market(monkeypatch, _market_row(price="100"))
    with Session(engine) as session:
        owner_address = "0x" + "a1" * 20
        user = User(wallet_address=owner_address, display_name="Alpha Team")
        session.add(user)
        session.flush()

        agent = _make_agent(
            session, name="Alpha Bot", ticker="ALPH", owner_address=owner_address,
            owner_user_id=user.id,
        )
        vault = _make_vault(session, agent, cash="1000", shares="1000", capacity="5000")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(days=8), price="1.00")
        _snapshot(session, vault, ts=FIXED_NOW, price="1.05")
        _profile(session, agent, "momentum")
        _deployment(session, agent, status="running", last_heartbeat_at=FIXED_NOW)
        _position(session, vault, agent, market="BTC-PERP", quantity="10", entry="100")
        _investor(session, vault, address="0x" + "99" * 20, shares="10")

        session.commit()
        agent_id = agent.id
        vault_id = vault.id

    return agent_id, vault_id


def test_published_agent_full_projection(client, published_world):
    agent_id, vault_id = published_world
    response = client.get(f"/v1/public/agents/{agent_id}")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["agent"]["id"] == agent_id
    assert body["agent"]["name"] == "Alpha Bot"
    assert body["agent"]["ticker"] == "ALPH"
    assert body["agent"]["strategy_category"] == "momentum"
    assert body["developer"] == {"id": body["developer"]["id"], "display_name": "Alpha Team"}
    assert body["mode"] == "live"
    assert body["runtime_status"] == "online"
    assert body["vault"]["id"] == vault_id
    assert body["close_only"] is False
    assert body["risk_state"] == "normal"
    assert body["investor_count"] == 1

    assert body["performance"] is not None
    assert isinstance(body["performance"]["return_all_time"], str)
    assert body["data_freshness"]["nav_status"] == "complete"
    assert body["data_freshness"]["latest_nav_at"] is not None

    # Open position is 1000 notional against NAV; capacity is 5000.
    assert Decimal(body["risk"]["largest_position_pct"]) > 0
    assert Decimal(body["risk"]["market_concentration_pct"]) == Decimal("1")
    assert isinstance(body["capacity_remaining"], str)


def test_runtime_status_none_without_a_deployment(client, engine, monkeypatch):
    _install_market(monkeypatch, _market_row())
    with Session(engine) as session:
        agent = _make_agent(session, name="No Deploy", ticker="NODP", owner_address="0x" + "b2" * 20)
        vault = _make_vault(session, agent, cash="1000", shares="1000")
        _snapshot(session, vault, ts=FIXED_NOW, price="1.00")
        session.commit()
        agent_id = agent.id

    body = client.get(f"/v1/public/agents/{agent_id}").json()
    assert body["runtime_status"] == "none"


def test_runtime_status_stale_for_degraded_deployment(client, engine, monkeypatch):
    _install_market(monkeypatch, _market_row())
    with Session(engine) as session:
        agent = _make_agent(session, name="Degraded", ticker="DEGR", owner_address="0x" + "c3" * 20)
        vault = _make_vault(session, agent, cash="1000", shares="1000")
        _snapshot(session, vault, ts=FIXED_NOW, price="1.00")
        _deployment(session, agent, status="degraded", last_heartbeat_at=FIXED_NOW)
        session.commit()
        agent_id = agent.id

    body = client.get(f"/v1/public/agents/{agent_id}").json()
    assert body["runtime_status"] == "stale"


# --- developer identity has no owner wallet / investor data -----------------


def test_no_owner_wallet_or_investor_data_in_body(client, published_world):
    agent_id, _vault_id = published_world
    body = client.get(f"/v1/public/agents/{agent_id}").json()

    from app.v1.schemas import PublicVaultOut

    forbidden = {
        "owner_address", "owner_wallet_address", "cash_balance", "gross_asset_value",
        "average_entry_share_price", "total_deposited", "total_withdrawn",
        "idempotency_key", "api_key", "api_key_hash",
    }
    assert forbidden.isdisjoint(body["vault"].keys())
    assert set(body["vault"].keys()) == set(PublicVaultOut.model_fields.keys())
    assert "id" in body["developer"] and "display_name" in body["developer"]
    assert set(body["developer"].keys()) == {"id", "display_name"}
    raw = client.get(f"/v1/public/agents/{agent_id}").text
    for term in forbidden:
        assert term not in raw


# --- close-only / risk_state --------------------------------------------------


def test_close_only_and_risk_state_reflect_vault_risk_state(client, engine, monkeypatch):
    _install_market(monkeypatch, _market_row())
    with Session(engine) as session:
        agent = _make_agent(session, name="Closed", ticker="CLSD", owner_address="0x" + "d4" * 20)
        vault = _make_vault(session, agent, cash="1000", shares="1000")
        _snapshot(session, vault, ts=FIXED_NOW, price="1.00")
        session.add(
            VaultRiskState(
                vault_id=vault.id, close_only=True, close_only_reason="drawdown",
            )
        )
        session.commit()
        agent_id = agent.id

    body = client.get(f"/v1/public/agents/{agent_id}").json()
    assert body["close_only"] is True
    assert body["risk_state"] == "drawdown"


# --- performance null when NAV is unavailable --------------------------------


def test_performance_null_and_nav_status_unavailable_when_mark_missing(client, engine, monkeypatch):
    # No market cache row installed for ETH-PERP: the open position cannot be
    # priced, so compute_nav's result is unavailable.
    _install_market(monkeypatch)
    with Session(engine) as session:
        agent = _make_agent(session, name="Stale Marks", ticker="STAL", owner_address="0x" + "e5" * 20)
        vault = _make_vault(session, agent, cash="1000", shares="1000")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(days=8), price="1.00")
        _snapshot(session, vault, ts=FIXED_NOW - timedelta(days=1), price="1.02")
        _position(session, vault, agent, market="ETH-PERP", quantity="5", entry="100")
        session.commit()
        agent_id = agent.id

    body = client.get(f"/v1/public/agents/{agent_id}").json()
    assert body["performance"] is None
    assert body["data_freshness"]["nav_status"] == "unavailable"
    # Historical drawdown/leverage stats still come through even though the
    # live mark is missing -- they are computed from persisted snapshots.
    assert body["risk"]["max_drawdown"] is not None
    # No live NAV to divide by: the position-concentration fields must be
    # null, never a fabricated percentage.
    assert body["risk"]["largest_position_pct"] is None
    assert body["capacity_remaining"] is None


# --- 404 parity: private / unpublished / archived / missing ------------------


@pytest.fixture()
def hidden_world(engine, monkeypatch):
    _install_market(monkeypatch, _market_row())
    with Session(engine) as session:
        private_agent = _make_agent(
            session, name="Private", ticker="PRIV", owner_address="0x" + "07" * 20,
            visibility="private",
        )
        _make_vault(session, private_agent, cash="1000", shares="1000")

        unpublished_agent = _make_agent(
            session, name="Unpub", ticker="UNPB", owner_address="0x" + "18" * 20,
            published=False,
        )
        _make_vault(session, unpublished_agent, cash="1000", shares="1000")

        archived_agent = _make_agent(
            session, name="Archived", ticker="ARCH", owner_address="0x" + "29" * 20,
            status="archived",
        )
        _make_vault(session, archived_agent, cash="1000", shares="1000")

        session.commit()
        return {
            "private": private_agent.id,
            "unpublished": unpublished_agent.id,
            "archived": archived_agent.id,
            "missing": 999999999,
        }


def _strip_request_id(body: dict) -> dict:
    return {k: v for k, v in body.items() if k != "request_id"}


def test_private_unpublished_archived_and_missing_are_identical_404s(client, hidden_world):
    bodies = []
    for key in ("private", "unpublished", "archived", "missing"):
        response = client.get(f"/v1/public/agents/{hidden_world[key]}")
        assert response.status_code == 404, (key, response.text)
        assert response.json()["code"] == "AGENT_NOT_FOUND"
        bodies.append(_strip_request_id(response.json()))

    first = bodies[0]
    for other in bodies[1:]:
        assert other == first


def test_agent_with_no_vault_is_404(client, engine, monkeypatch):
    _install_market(monkeypatch, _market_row())
    with Session(engine) as session:
        agent = _make_agent(session, name="No Vault", ticker="NOVL", owner_address="0x" + "3a" * 20)
        session.commit()
        agent_id = agent.id

    response = client.get(f"/v1/public/agents/{agent_id}")
    assert response.status_code == 404
    assert response.json()["code"] == "AGENT_NOT_FOUND"


# --- query budget -------------------------------------------------------------


def test_detail_render_query_count_is_bounded(client, published_world, engine):
    agent_id, _vault_id = published_world
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get(f"/v1/public/agents/{agent_id}")
    assert response.status_code == 200
    assert counter.total <= 15, counter.statements


def test_detail_exposes_backend_normalized_lifecycle(client, published_world):
    """Plan 7 Phase 2: the public detail carries the backend-normalized lifecycle
    (never inferred client-side) and execution stays disabled."""
    agent_id, _vault_id = published_world
    body = client.get(f"/v1/public/agents/{agent_id}").json()
    assert "lifecycle" in body
    assert body["lifecycle"] in {
        "DRAFT", "AWAITING_ACCOUNT", "AWAITING_API_KEY", "AWAITING_REGISTRATION",
        "AWAITING_FUNDING", "READY", "ACTIVE", "PAUSED", "HALTED", "ARCHIVED", "BLOCKED",
    }
    assert body["execution_enabled"] is False
