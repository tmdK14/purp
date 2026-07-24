"""``GET /v1/developers`` and ``GET /v1/developers/{id}``: the public,
unauthenticated developer directory.

Aggregates are computed in Python from a handful of bounded, narrow queries
(the same pattern ``explore_stats_endpoint``/Task A3 uses), not one query per
developer. The fixture drives ``refresh_marketplace_metrics`` (Task A1's real
precompute path) rather than hand-writing ``VaultMarketplaceMetrics`` rows, so
``combined_paper_aum`` can never drift from what the real computation would
produce; fee-ledger rows are hand-written ``FeeAccrual`` rows because the
public developer directory is the only surface that sums them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import AgentProfileVersion, StrategyAgent
from app.services import queries
from app.v1.models import FeeAccrual, NavSnapshot, Position, User, Vault, VaultRiskLimits
from app.v1.money import q
from app.v1.public_cursor import decode_cursor, encode_cursor
from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics

from app.tests.conftest import count_queries


FIXED_NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
_counter = count(1)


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


# --- fixture builders ----------------------------------------------------


def _make_user(session, *, wallet_address, display_name="") -> User:
    user = User(wallet_address=wallet_address, display_name=display_name)
    session.add(user)
    session.flush()
    return user


def _make_agent(
    session,
    *,
    name,
    ticker,
    owner_address,
    owner_user_id=None,
    status="paper",
    visibility="public",
    published=True,
    archived_at=None,
) -> StrategyAgent:
    n = next(_counter)
    agent = StrategyAgent(
        owner_address=owner_address,
        owner_wallet_address=owner_address,
        owner_user_id=owner_user_id,
        name=name,
        slug=f"{name.lower().replace(' ', '-')}-{n}",
        ticker=ticker,
        status=status,
        visibility=visibility,
        published_at=FIXED_NOW - timedelta(days=180) if published else None,
        archived_at=archived_at,
        created_at=FIXED_NOW - timedelta(days=180) + timedelta(seconds=n),
    )
    session.add(agent)
    session.flush()
    return agent


def _make_vault(
    session, agent, *, cash, shares, created_at=None, capacity="0"
) -> Vault:
    vault = Vault(
        agent_id=agent.id,
        name=f"{agent.name} Vault",
        mode="paper",
        status="active",
        capacity=q(Decimal(capacity)),
        cash_balance=q(Decimal(cash)),
        total_shares=q(Decimal(shares)),
        share_price=q(Decimal("1")),
        high_water_mark=q(Decimal("1")),
        performance_fee_bps=1000,
        deposits_enabled=True,
        created_at=created_at or (FIXED_NOW - timedelta(days=90)),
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
    )
    session.add(row)
    session.flush()
    return row


def _markets(session, vault, markets) -> None:
    session.add(VaultRiskLimits(vault_id=vault.id, allowed_markets=markets))
    session.flush()


def _strategy(session, agent, trading_style="momentum") -> None:
    version = AgentProfileVersion(agent_id=agent.id, version=1, trading_style=trading_style)
    session.add(version)
    session.flush()
    agent.active_profile_version_id = version.id
    session.add(agent)
    session.flush()


def _fee_accrual(session, vault, agent, *, developer_fee, status="settled") -> FeeAccrual:
    row = FeeAccrual(
        vault_id=vault.id,
        agent_id=agent.id,
        period_start=FIXED_NOW - timedelta(days=30),
        period_end=FIXED_NOW,
        gross_performance_fee=q(Decimal(developer_fee) * 2),
        developer_fee=q(Decimal(developer_fee)),
        protocol_fee=q(Decimal(developer_fee)),
        status=status,
        settled_at=FIXED_NOW,
    )
    session.add(row)
    session.flush()
    return row


@dataclass
class SeededDirectory:
    dana_id: int  # two active public agents + one archived public agent, priced
    dana_agent_a: int
    dana_agent_b: int
    dana_archived_agent: int
    dana_archived_vault_created_at: datetime
    erin_id: int  # one active public agent, unpriced (shadow/no snapshot -> NAV unavailable)
    erin_agent: int
    frank_id: int  # display_name unset -> truncated wallet fallback
    frank_wallet: str
    frank_agent: int
    private_agent_owner_id: int  # only a private agent -> zero public agents
    no_user_agent_id: int  # owner_user_id is None -> excluded entirely


@pytest.fixture()
def seeded_directory(engine, monkeypatch) -> SeededDirectory:
    # No cached market rows -> any open position has no available mark, so
    # erin's vault (below) computes an explicit nav_status='unavailable',
    # never a fabricated aum of 0 -- same mechanism
    # test_v1_marketplace_metrics.py::test_unavailable_nav_marks_status_not_zero uses.
    monkeypatch.setattr(
        queries, "get_rows_snapshot", lambda session: queries.RowsCacheSnapshot(rows=[], age_seconds=0.0, generation=1)
    )
    with Session(engine) as session:
        dana = _make_user(session, wallet_address="0x" + "d1" * 20, display_name="Dana Devs")

        dana_agent_a = _make_agent(
            session, name="Dana Alpha", ticker="DNAA", owner_address=dana.wallet_address, owner_user_id=dana.id
        )
        dana_vault_a = _make_vault(
            session, dana_agent_a, cash="1000", shares="1000", created_at=FIXED_NOW - timedelta(days=120)
        )
        _snapshot(session, dana_vault_a, ts=FIXED_NOW, price="1.1")
        _markets(session, dana_vault_a, ["BTC-PERP"])
        _strategy(session, dana_agent_a)

        dana_agent_b = _make_agent(
            session, name="Dana Beta", ticker="DNAB", owner_address=dana.wallet_address, owner_user_id=dana.id
        )
        dana_vault_b = _make_vault(
            session, dana_agent_b, cash="500", shares="500", created_at=FIXED_NOW - timedelta(days=60)
        )
        _snapshot(session, dana_vault_b, ts=FIXED_NOW, price="1.0")
        _markets(session, dana_vault_b, ["ETH-PERP"])
        _strategy(session, dana_agent_b)

        # Archived public agent: still counts toward agent_count/track_record,
        # excluded from active_agent_count/combined_paper_aum/the agents list.
        dana_archived_vault_created_at = FIXED_NOW - timedelta(days=300)
        dana_archived_agent = _make_agent(
            session,
            name="Dana Gone",
            ticker="DNAG",
            owner_address=dana.wallet_address,
            owner_user_id=dana.id,
            status="archived",
            archived_at=FIXED_NOW - timedelta(days=10),
        )
        dana_archived_vault = _make_vault(
            session, dana_archived_agent, cash="10", shares="10", created_at=dana_archived_vault_created_at
        )

        _fee_accrual(session, dana_vault_a, dana_agent_a, developer_fee="5.5")
        _fee_accrual(session, dana_vault_b, dana_agent_b, developer_fee="2.5")
        _fee_accrual(session, dana_archived_vault, dana_archived_agent, developer_fee="1.0")
        # A pending (unsettled) accrual must never count.
        _fee_accrual(session, dana_vault_a, dana_agent_a, developer_fee="99", status="pending")

        erin = _make_user(session, wallet_address="0x" + "e2" * 20, display_name="Erin")
        erin_agent = _make_agent(
            session, name="Erin Shadow", ticker="ERIN", owner_address=erin.wallet_address, owner_user_id=erin.id
        )
        erin_vault = _make_vault(session, erin_agent, cash="200", shares="200")
        # An open position with no cached mark (see monkeypatch above) makes
        # NAV explicitly unavailable -- never a fabricated aum of 0.
        session.add(
            Position(
                vault_id=erin_vault.id, agent_id=erin_agent.id, market="SOL-PERP", side="long",
                quantity=q(Decimal("1")), entry_price=q(Decimal("10")), status="open",
            )
        )
        _markets(session, erin_vault, ["SOL-PERP"])
        _strategy(session, erin_agent)

        frank_wallet = "0x" + "f3" * 20
        frank = _make_user(session, wallet_address=frank_wallet, display_name="")
        frank_agent = _make_agent(
            session, name="Frank Fund", ticker="FRNK", owner_address=frank_wallet, owner_user_id=frank.id
        )
        frank_vault = _make_vault(session, frank_agent, cash="10", shares="10")
        _snapshot(session, frank_vault, ts=FIXED_NOW, price="1.0")
        _markets(session, frank_vault, ["BTC-PERP"])
        _strategy(session, frank_agent)

        private_owner = _make_user(session, wallet_address="0x" + "07" * 20, display_name="Private Only")
        private_agent = _make_agent(
            session,
            name="Private Agent",
            ticker="PRIV",
            owner_address=private_owner.wallet_address,
            owner_user_id=private_owner.id,
            visibility="private",
        )
        _make_vault(session, private_agent, cash="1000", shares="1000")

        no_user_agent = _make_agent(
            session, name="No User Agent", ticker="NOUS", owner_address="0x" + "18" * 20, owner_user_id=None
        )
        _make_vault(session, no_user_agent, cash="1000", shares="1000")

        session.commit()
        refresh_marketplace_metrics(session, now=FIXED_NOW)
        session.commit()

        return SeededDirectory(
            dana_id=dana.id,
            dana_agent_a=dana_agent_a.id,
            dana_agent_b=dana_agent_b.id,
            dana_archived_agent=dana_archived_agent.id,
            dana_archived_vault_created_at=dana_archived_vault_created_at,
            erin_id=erin.id,
            erin_agent=erin_agent.id,
            frank_id=frank.id,
            frank_wallet=frank_wallet,
            frank_agent=frank_agent.id,
            private_agent_owner_id=private_owner.id,
            no_user_agent_id=no_user_agent.id,
        )


def _by_id(body, developer_id):
    return next(item for item in body["items"] if item["id"] == developer_id)


# --- aggregation matches hand-computed fixture -------------------------------


def test_dana_card_aggregates_active_and_archived_correctly(client, seeded_directory):
    body = client.get("/v1/developers?limit=100").json()
    dana = _by_id(body, seeded_directory.dana_id)
    assert dana["display_name"] == "Dana Devs"
    assert dana["agent_count"] == 3
    assert dana["active_agent_count"] == 2
    # combined_paper_aum reads live-computed NAV (cash + open positions, no
    # positions here), not the historical NavSnapshot rows used for sparklines.
    assert Decimal(dana["combined_paper_aum"]) == Decimal("1500")  # 1000 (a) + 500 (b) cash
    assert Decimal(dana["simulated_fees_earned"]) == Decimal("9.0")  # 5.5 + 2.5 + 1.0, pending excluded
    # track_record_seconds is computed against the real request time (like
    # every other "now"-based field on public routes), not the fixture's
    # FIXED_NOW -- assert against the actual oldest-vault age within a
    # generous tolerance instead of an exact FIXED_NOW-derived value.
    expected_age = (datetime.now(timezone.utc) - seeded_directory.dana_archived_vault_created_at).total_seconds()
    assert abs(dana["track_record_seconds"] - expected_age) < 30


def test_erin_card_has_null_combined_aum_when_nav_unavailable(client, seeded_directory):
    body = client.get("/v1/developers?limit=100").json()
    erin = _by_id(body, seeded_directory.erin_id)
    assert erin["agent_count"] == 1
    assert erin["active_agent_count"] == 1
    assert erin["combined_paper_aum"] is None
    assert Decimal(erin["simulated_fees_earned"]) == Decimal("0")


# --- wallet address never leaks -----------------------------------------


def test_frank_falls_back_to_truncated_wallet_and_full_wallet_never_appears(client, seeded_directory):
    response = client.get("/v1/developers?limit=100")
    body = response.json()
    frank = _by_id(body, seeded_directory.frank_id)
    truncated = f"{seeded_directory.frank_wallet[:6]}…{seeded_directory.frank_wallet[-4:]}"
    assert frank["display_name"] == truncated
    assert seeded_directory.frank_wallet not in response.text


# --- private agents / no-user agents excluded from everything ---------------


def test_private_agent_owner_is_absent_from_directory(client, seeded_directory):
    body = client.get("/v1/developers?limit=100").json()
    ids = {item["id"] for item in body["items"]}
    assert seeded_directory.private_agent_owner_id not in ids


def test_developer_without_public_agents_404s(client, seeded_directory):
    response = client.get(f"/v1/developers/{seeded_directory.private_agent_owner_id}")
    assert response.status_code == 404
    assert response.json()["code"] == "DEVELOPER_NOT_FOUND"


def test_nonexistent_developer_id_404s_identically(client, seeded_directory):
    absent = client.get(f"/v1/developers/{seeded_directory.private_agent_owner_id}")
    nonexistent = client.get("/v1/developers/999999")
    assert nonexistent.status_code == 404
    assert nonexistent.json()["code"] == absent.json()["code"] == "DEVELOPER_NOT_FOUND"
    assert set(nonexistent.json().keys()) == set(absent.json().keys())


def test_no_owner_user_agent_never_creates_a_developer(client, seeded_directory):
    # The agent with no owner_user_id must not surface as developer id 0/None
    # or otherwise corrupt the directory.
    body = client.get("/v1/developers?limit=100").json()
    assert all(item["id"] is not None for item in body["items"])
    assert len(body["items"]) == 3  # dana, erin, frank only


# --- ordering: combined_paper_aum desc, NULLs last, id desc tiebreak -------


def test_directory_orders_by_combined_aum_desc_nulls_last(client, seeded_directory):
    body = client.get("/v1/developers?limit=100").json()
    ids = [item["id"] for item in body["items"]]
    # dana (1650) > frank (10) > erin (null, sorts last)
    assert ids == [seeded_directory.dana_id, seeded_directory.frank_id, seeded_directory.erin_id]


def test_directory_pagination_round_trip_is_disjoint_and_ordered(client, seeded_directory):
    p1 = client.get("/v1/developers?limit=2").json()
    assert p1["next_cursor"]
    p2 = client.get(f"/v1/developers?limit=2&cursor={p1['next_cursor']}").json()
    ids1 = [i["id"] for i in p1["items"]]
    ids2 = [i["id"] for i in p2["items"]]
    assert set(ids1).isdisjoint(ids2)
    assert len(ids1) == 2
    assert len(ids2) == 1
    assert ids1 + ids2 == [
        seeded_directory.dana_id, seeded_directory.frank_id, seeded_directory.erin_id
    ]


def test_directory_default_limit_and_max(client, seeded_directory):
    default_page = client.get("/v1/developers").json()
    assert len(default_page["items"]) <= 24
    too_big = client.get("/v1/developers?limit=101")
    assert too_big.status_code == 422


def test_directory_rejects_tampered_cursor(client, seeded_directory):
    p1 = client.get("/v1/developers?limit=1").json()
    good = p1["next_cursor"]
    assert good
    tampered = good[:-1] + ("A" if good[-1] != "A" else "B")
    response = client.get(f"/v1/developers?limit=1&cursor={tampered}")
    assert response.status_code == 422


def test_cursor_helpers_round_trip_null_value():
    token = encode_cursor("combined_aum", None, 7)
    value, last_id = decode_cursor(token, expected_sort="combined_aum")
    assert value is None
    assert last_id == 7


# --- developer profile --------------------------------------------------


def test_profile_has_card_fields_and_active_agents(client, seeded_directory):
    body = client.get(f"/v1/developers/{seeded_directory.dana_id}").json()
    assert body["id"] == seeded_directory.dana_id
    assert body["agent_count"] == 3
    assert body["active_agent_count"] == 2
    active_ids = {a["agent_id"] for a in body["agents"]}
    assert active_ids == {seeded_directory.dana_agent_a, seeded_directory.dana_agent_b}
    assert body["repository_url"] is None


def test_profile_archived_agents_listed_separately(client, seeded_directory):
    body = client.get(f"/v1/developers/{seeded_directory.dana_id}").json()
    archived_ids = {a["id"] for a in body["archived_agents"]}
    assert archived_ids == {seeded_directory.dana_archived_agent}
    active_ids = {a["agent_id"] for a in body["agents"]}
    assert seeded_directory.dana_archived_agent not in active_ids
    archived = next(a for a in body["archived_agents"] if a["id"] == seeded_directory.dana_archived_agent)
    assert archived["name"] == "Dana Gone"
    assert archived["ticker"] == "DNAG"
    assert archived["archived_at"] is not None


def test_profile_agent_card_has_full_explore_shape(client, seeded_directory):
    body = client.get(f"/v1/developers/{seeded_directory.dana_id}").json()
    card = body["agents"][0]
    for key in (
        "agent_id", "vault_id", "name", "slug", "ticker", "developer", "mode",
        "runtime_status", "aum", "capacity", "sparkline", "nav_status",
    ):
        assert key in card


# --- query budget: bounded, not one query per developer ---------------------


def test_directory_list_query_budget_is_bounded(client, seeded_directory, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get("/v1/developers?limit=24")
    assert response.status_code == 200
    assert counter.total <= 5, counter.statements


def test_directory_profile_query_budget_is_bounded(client, seeded_directory, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get(f"/v1/developers/{seeded_directory.dana_id}")
    assert response.status_code == 200
    assert counter.total <= 8, counter.statements
