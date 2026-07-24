"""``GET /v1/explore/agents``: the public, unauthenticated marketplace list.

The fixture builds real StrategyAgent/Vault/NavSnapshot rows and drives
``refresh_marketplace_metrics`` (the same precompute path Task A1 shipped)
rather than hand-writing VaultMarketplaceMetrics rows, so the metrics this
endpoint reads can never drift from what the real computation would produce.
Exact sort-order fixtures reuse the same cash/shares magnitudes already
pinned by ``test_v1_marketplace_metrics.py::test_trending_score_is_not_raw_return_ordering``
so the trending-vs-return_7d inequality is proven, not assumed.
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
from app.v1.models import NavSnapshot, User, Vault, VaultMarketplaceMetrics, VaultRiskLimits
from app.v1.money import q
from app.v1.public_cursor import decode_cursor, encode_cursor
from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics

from app.tests.conftest import count_queries


FIXED_NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
_counter = count(1)


# --- engine / client -----------------------------------------------------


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


# --- fixture builders ------------------------------------------------------


def _make_agent(
    session,
    *,
    name,
    ticker,
    owner_address,
    status="paper",
    visibility="public",
    published=True,
    avatar_url="",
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
        avatar_url=avatar_url,
        status=status,
        visibility=visibility,
        published_at=FIXED_NOW - timedelta(days=180) if published else None,
        created_at=FIXED_NOW - timedelta(days=180) + timedelta(seconds=n),
    )
    session.add(agent)
    session.flush()
    return agent


def _make_vault(
    session,
    agent,
    *,
    cash,
    shares,
    mode="paper",
    status="active",
    deposits_enabled=True,
    capacity="0",
    created_at=None,
) -> Vault:
    vault = Vault(
        agent_id=agent.id,
        name=f"{agent.name} Vault",
        mode=mode,
        status=status,
        capacity=q(Decimal(capacity)),
        cash_balance=q(Decimal(cash)),
        total_shares=q(Decimal(shares)),
        share_price=q(Decimal("1")),
        high_water_mark=q(Decimal("1")),
        performance_fee_bps=0,
        deposits_enabled=deposits_enabled,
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


def _strategy(session, agent, trading_style) -> None:
    version = AgentProfileVersion(agent_id=agent.id, version=1, trading_style=trading_style)
    session.add(version)
    session.flush()
    agent.active_profile_version_id = version.id
    session.add(agent)
    session.flush()


@dataclass
class SeededMarketplace:
    owner_address: str
    alpha: int  # tiny aum, big return_7d -> low trending
    beta: int   # large aum, modest return_7d -> high trending
    gamma: int  # shadow mode, no snapshots
    delta: int  # restricted_live (public "live"), has a drawdown
    epsilon: int  # young vault (5 days old)
    zeta: int   # old vault (200 days old)
    private_vault_id: int
    unpublished_vault_id: int
    archived_vault_id: int


@pytest.fixture()
def seeded_marketplace(engine) -> SeededMarketplace:
    with Session(engine) as session:
        owner_address = "0x" + "a1" * 20

        # Same cash/shares magnitudes as the pinned unit test in
        # test_v1_marketplace_metrics.py::test_trending_score_is_not_raw_return_ordering
        # so trending_beta > trending_alpha is a proven inequality, not a guess.
        alpha_agent = _make_agent(session, name="Alpha Bot", ticker="ALPH", owner_address=owner_address)
        alpha_vault = _make_vault(session, alpha_agent, cash="1", shares="1", capacity="1000")
        _snapshot(session, alpha_vault, ts=FIXED_NOW - timedelta(days=8), price="100")
        _snapshot(session, alpha_vault, ts=FIXED_NOW, price="140")
        _markets(session, alpha_vault, ["BTC-PERP"])
        _strategy(session, alpha_agent, "momentum")

        beta_owner = "0x" + "b2" * 20
        beta_agent = _make_agent(session, name="Beta Fund", ticker="BETA", owner_address=beta_owner)
        beta_user = User(wallet_address=beta_owner, display_name="Beta Team")
        session.add(beta_user)
        session.flush()
        beta_agent.owner_user_id = beta_user.id
        session.add(beta_agent)
        session.flush()
        beta_vault = _make_vault(session, beta_agent, cash="100000", shares="100000", capacity="1000000")
        _snapshot(session, beta_vault, ts=FIXED_NOW - timedelta(days=8), price="100")
        _snapshot(session, beta_vault, ts=FIXED_NOW, price="105")
        _markets(session, beta_vault, ["ETH-PERP"])
        _strategy(session, beta_agent, "mean_reversion")

        gamma_agent = _make_agent(session, name="Gamma Vault", ticker="GAMA", owner_address="0x" + "c3" * 20)
        gamma_vault = _make_vault(
            session, gamma_agent, cash="5000", shares="5000", mode="shadow", deposits_enabled=False
        )
        _markets(session, gamma_vault, ["BTC-PERP"])
        _strategy(session, gamma_agent, "momentum")

        delta_agent = _make_agent(session, name="Delta Systems", ticker="DELT", owner_address="0x" + "d4" * 20)
        delta_vault = _make_vault(
            session, delta_agent, cash="20000", shares="20000", mode="restricted_live", capacity="50000"
        )
        _snapshot(session, delta_vault, ts=FIXED_NOW - timedelta(days=40), price="100")
        _snapshot(session, delta_vault, ts=FIXED_NOW - timedelta(days=31), price="90")
        _snapshot(session, delta_vault, ts=FIXED_NOW, price="95")
        _markets(session, delta_vault, ["SOL-PERP"])
        _strategy(session, delta_agent, "arbitrage")

        epsilon_agent = _make_agent(session, name="Epsilon Fund", ticker="EPSI", owner_address="0x" + "e5" * 20)
        epsilon_vault = _make_vault(
            session, epsilon_agent, cash="7000", shares="7000",
            created_at=FIXED_NOW - timedelta(days=5),
        )
        _markets(session, epsilon_vault, ["BTC-PERP"])
        _strategy(session, epsilon_agent, "momentum")

        zeta_agent = _make_agent(session, name="Zeta Capital", ticker="ZETA", owner_address="0x" + "f6" * 20)
        zeta_vault = _make_vault(
            session, zeta_agent, cash="3000", shares="3000",
            created_at=FIXED_NOW - timedelta(days=200),
        )
        _markets(session, zeta_vault, ["ETH-PERP"])
        _strategy(session, zeta_agent, "mean_reversion")

        private_agent = _make_agent(
            session, name="Private Agent", ticker="PRIV", owner_address="0x" + "07" * 20, visibility="private"
        )
        private_vault = _make_vault(session, private_agent, cash="1000", shares="1000")

        unpublished_agent = _make_agent(
            session, name="Unpub Agent", ticker="UNPB", owner_address="0x" + "18" * 20, published=False
        )
        unpublished_vault = _make_vault(session, unpublished_agent, cash="1000", shares="1000")

        archived_agent = _make_agent(
            session, name="Archived Agent", ticker="ARCH", owner_address="0x" + "29" * 20, status="archived"
        )
        archived_vault = _make_vault(session, archived_agent, cash="1000", shares="1000")

        session.commit()

        refresh_marketplace_metrics(session, now=FIXED_NOW)
        session.commit()

        return SeededMarketplace(
            owner_address=owner_address,
            alpha=alpha_vault.id,
            beta=beta_vault.id,
            gamma=gamma_vault.id,
            delta=delta_vault.id,
            epsilon=epsilon_vault.id,
            zeta=zeta_vault.id,
            private_vault_id=private_vault.id,
            unpublished_vault_id=unpublished_vault.id,
            archived_vault_id=archived_vault.id,
        )


def _all_vault_ids(body) -> list[int]:
    return [item["vault_id"] for item in body["items"]]


# --- cursor round trip / tamper --------------------------------------------


def test_cursor_round_trips():
    token = encode_cursor("trending", "0.500000000000000000", 42)
    value, last_id = decode_cursor(token, expected_sort="trending")
    assert value == "0.500000000000000000"
    assert last_id == 42


def test_cursor_round_trips_null_value():
    token = encode_cursor("risk_adjusted", None, 7)
    value, last_id = decode_cursor(token, expected_sort="risk_adjusted")
    assert value is None
    assert last_id == 7


def test_decode_cursor_rejects_mismatched_sort():
    token = encode_cursor("trending", "1", 1)
    with pytest.raises(Exception) as excinfo:
        decode_cursor(token, expected_sort="return_7d")
    assert getattr(excinfo.value, "status_code", None) == 422


def test_decode_cursor_rejects_malformed_input():
    with pytest.raises(Exception) as excinfo:
        decode_cursor("not-valid-base64url!!", expected_sort="trending")
    assert getattr(excinfo.value, "status_code", None) == 422


def test_explore_rejects_tampered_cursor(client, seeded_marketplace):
    p1 = client.get("/v1/explore/agents?limit=2").json()
    good = p1["next_cursor"]
    assert good
    tampered = good[:-1] + ("A" if good[-1] != "A" else "B")
    response = client.get(f"/v1/explore/agents?limit=2&cursor={tampered}")
    assert response.status_code in (422,), response.text


def test_explore_rejects_cursor_minted_for_a_different_sort(client, seeded_marketplace):
    p1 = client.get("/v1/explore/agents?sort=trending&limit=2").json()
    cursor = p1["next_cursor"]
    response = client.get(f"/v1/explore/agents?sort=return_7d&limit=2&cursor={cursor}")
    assert response.status_code == 422
    assert response.json()["code"] == "CURSOR_INVALID"


# --- pagination stability ---------------------------------------------------


def test_explore_page_is_keyset_stable(client, seeded_marketplace):
    p1 = client.get("/v1/explore/agents?limit=2").json()
    p2 = client.get(f"/v1/explore/agents?limit=2&cursor={p1['next_cursor']}").json()
    ids = [i["vault_id"] for i in p1["items"] + p2["items"]]
    assert len(ids) == len(set(ids)) == 4


def test_explore_pages_cover_disjoint_ordered_ranges(client, seeded_marketplace):
    p1 = client.get("/v1/explore/agents?sort=aum&limit=3").json()
    p2 = client.get(f"/v1/explore/agents?sort=aum&limit=3&cursor={p1['next_cursor']}").json()
    ids1, ids2 = _all_vault_ids(p1), _all_vault_ids(p2)
    assert set(ids1).isdisjoint(ids2)

    def _aum(item):
        return Decimal(item["aum"]) if item["aum"] is not None else None

    values = [v for v in (_aum(i) for i in p1["items"] + p2["items"]) if v is not None]
    assert values == sorted(values, reverse=True)


def test_explore_default_limit_and_max(client, seeded_marketplace):
    default_page = client.get("/v1/explore/agents").json()
    assert len(default_page["items"]) <= 24
    too_big = client.get("/v1/explore/agents?limit=101")
    assert too_big.status_code == 422


# --- default ranking is not raw return --------------------------------------


def test_default_sort_differs_from_return_7d(client, seeded_marketplace):
    trending_first = client.get("/v1/explore/agents?sort=trending&limit=1").json()["items"][0]
    return_first = client.get("/v1/explore/agents?sort=return_7d&limit=1").json()["items"][0]
    assert trending_first["vault_id"] == seeded_marketplace.beta
    assert return_first["vault_id"] == seeded_marketplace.alpha
    assert trending_first["vault_id"] != return_first["vault_id"]


# --- eligibility: private/unpublished/archived never appear ----------------


def test_ineligible_agents_never_appear(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100").json()
    ids = set(_all_vault_ids(body))
    assert seeded_marketplace.private_vault_id not in ids
    assert seeded_marketplace.unpublished_vault_id not in ids
    assert seeded_marketplace.archived_vault_id not in ids
    assert seeded_marketplace.alpha in ids


# --- filters narrow ----------------------------------------------------------


def test_mode_filter_narrows(client, seeded_marketplace):
    unfiltered = client.get("/v1/explore/agents?limit=100").json()
    filtered = client.get("/v1/explore/agents?limit=100&mode=paper").json()
    assert len(filtered["items"]) < len(unfiltered["items"])
    assert all(item["mode"] == "paper" for item in filtered["items"])


def test_mode_filter_maps_live_to_restricted_live(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100&mode=live").json()
    ids = _all_vault_ids(body)
    assert ids == [seeded_marketplace.delta]
    assert body["items"][0]["mode"] == "live"


def test_market_filter_narrows(client, seeded_marketplace):
    unfiltered = client.get("/v1/explore/agents?limit=100").json()
    filtered = client.get("/v1/explore/agents?limit=100&market=SOL-PERP").json()
    assert len(filtered["items"]) < len(unfiltered["items"])
    assert _all_vault_ids(filtered) == [seeded_marketplace.delta]


def test_strategy_filter_narrows(client, seeded_marketplace):
    unfiltered = client.get("/v1/explore/agents?limit=100").json()
    filtered = client.get("/v1/explore/agents?limit=100&strategy=arbitrage").json()
    assert len(filtered["items"]) < len(unfiltered["items"])
    assert _all_vault_ids(filtered) == [seeded_marketplace.delta]


def test_deposits_open_filter_narrows(client, seeded_marketplace):
    unfiltered = client.get("/v1/explore/agents?limit=100").json()
    filtered = client.get("/v1/explore/agents?limit=100&deposits_open=true").json()
    assert len(filtered["items"]) < len(unfiltered["items"])
    assert seeded_marketplace.gamma not in _all_vault_ids(filtered)
    assert seeded_marketplace.delta not in _all_vault_ids(filtered)  # restricted_live -> never deposits_open


def test_min_track_days_filter_narrows(client, seeded_marketplace):
    unfiltered = client.get("/v1/explore/agents?limit=100").json()
    filtered = client.get("/v1/explore/agents?limit=100&min_track_days=30").json()
    assert len(filtered["items"]) < len(unfiltered["items"])
    assert seeded_marketplace.epsilon not in _all_vault_ids(filtered)


def test_max_drawdown_filter_narrows(client, seeded_marketplace):
    unfiltered = client.get("/v1/explore/agents?limit=100").json()
    filtered = client.get("/v1/explore/agents?limit=100&max_drawdown=-0.05").json()
    assert len(filtered["items"]) < len(unfiltered["items"])
    assert seeded_marketplace.delta not in _all_vault_ids(filtered)


def test_q_matches_ticker_prefix_case_insensitively(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100&q=bet").json()
    assert _all_vault_ids(body) == [seeded_marketplace.beta]


# --- privacy ------------------------------------------------------------


def test_explore_never_exposes_owner_wallet(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100").text
    assert seeded_marketplace.owner_address not in body
    assert "owner_address" not in body
    assert "owner_wallet_address" not in body


def test_explore_developer_identity_is_public_shape(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100").json()
    beta = next(i for i in body["items"] if i["vault_id"] == seeded_marketplace.beta)
    assert beta["developer"]["display_name"] == "Beta Team"
    alpha = next(i for i in body["items"] if i["vault_id"] == seeded_marketplace.alpha)
    assert "…" in alpha["developer"]["display_name"]  # truncated address fallback


# --- card shape ---------------------------------------------------------


def test_card_has_sparkline_capped_at_32_and_decimal_strings(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100").json()
    beta = next(i for i in body["items"] if i["vault_id"] == seeded_marketplace.beta)
    assert isinstance(beta["sparkline"], list)
    assert len(beta["sparkline"]) <= 32
    assert all(isinstance(point, str) for point in beta["sparkline"])
    assert isinstance(beta["aum"], str)
    assert isinstance(beta["capacity"], str)


def test_capacity_remaining_null_when_unlimited(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100").json()
    gamma = next(i for i in body["items"] if i["vault_id"] == seeded_marketplace.gamma)
    assert gamma["capacity"] == "0.000000000000000000"
    assert gamma["capacity_remaining"] is None


def test_capacity_remaining_computed_when_capped(client, seeded_marketplace):
    body = client.get("/v1/explore/agents?limit=100").json()
    alpha = next(i for i in body["items"] if i["vault_id"] == seeded_marketplace.alpha)
    assert alpha["capacity"] == "1000.000000000000000000"
    assert Decimal(alpha["capacity_remaining"]) == Decimal("999")


# --- query budget ---------------------------------------------------------


def test_explore_page_render_is_at_most_three_queries(client, seeded_marketplace, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get("/v1/explore/agents?limit=24")
    assert response.status_code == 200
    assert counter.total <= 3, counter.statements
