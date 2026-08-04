"""``GET /v1/explore/stats``: aggregate marketplace statistics (no auth).

Mirrors ``test_v1_public_explore.py``'s fixture style: real StrategyAgent/
Vault/NavSnapshot rows driven through ``refresh_marketplace_metrics`` so the
metrics this endpoint aggregates can never drift from the real precompute
path. Eligibility (not archived, published, public) is proven the same way:
private/unpublished/archived vaults must never influence any of the four
numbers this endpoint reports.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.database import get_session
from app.main import app
from app.models import StrategyAgent
from app.services import queries
from app.v1.models import (
    Fill,
    NavSnapshot,
    Order,
    Position,
    User,
    Vault,
    VaultAccount,
    VaultMarketplaceMetrics,
)
from app.v1.money import q
from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics

from app.tests.conftest import count_queries


def _install_market(monkeypatch, *rows: dict) -> None:
    """Mirrors test_v1_marketplace_metrics.py::install_market: an empty market
    cache means every position mark is missing, which is what makes
    compute_nav report a vault's NAV as unavailable (not merely "no snapshot
    history yet", which does not by itself make NAV unavailable)."""
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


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
        ticker=name[:4].upper(),
        status=status,
        visibility=visibility,
        published_at=FIXED_NOW - timedelta(days=180) if published else None,
        created_at=FIXED_NOW - timedelta(days=180) + timedelta(seconds=n),
    )
    session.add(agent)
    session.flush()
    return agent


def _make_vault(session, agent, *, cash, shares, mode="restricted_live") -> Vault:
    vault = Vault(
        agent_id=agent.id,
        name=f"{agent.name} Vault",
        mode=mode,
        status="active",
        capacity=q(Decimal("0")),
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
    )
    session.add(row)
    session.flush()
    return row


def _account(session, vault, user, *, shares) -> VaultAccount:
    row = VaultAccount(vault_id=vault.id, user_id=user.id, share_balance=q(Decimal(shares)))
    session.add(row)
    session.flush()
    return row


def _fill(session, vault, agent, *, filled_at, created_at=None) -> Fill:
    n = next(_counter)
    order = Order(
        trade_intent_id=n,  # no FK enforcement on the SQLite test engine
        vault_id=vault.id,
        agent_id=agent.id,
        execution_mode="restricted_live",
        market="BTC-PERP",
        side="long",
        action="open",
        order_type="market",
        quantity=Decimal("1"),
        filled_quantity=Decimal("1"),
        remaining_quantity=Decimal("0"),
        notional=Decimal("100"),
        status="filled",
        client_order_id=f"co-{n}",
    )
    session.add(order)
    session.flush()
    fill = Fill(
        order_id=order.id,
        venue_fill_id=f"vf-{n}",
        quantity=Decimal("1"),
        price=Decimal("100"),
        notional=Decimal("100"),
        fee=Decimal("0.05"),
        filled_at=filled_at,
        created_at=created_at or filled_at,
    )
    session.add(fill)
    session.flush()
    return fill


class Seeded:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


@pytest.fixture()
def stats_marketplace(engine, monkeypatch) -> Seeded:
    _install_market(monkeypatch)  # no rows: every market is unpriced
    with Session(engine) as session:
        user_a = User(wallet_address="0x" + "a1" * 20)
        user_b = User(wallet_address="0x" + "b2" * 20)
        session.add(user_a)
        session.add(user_b)
        session.flush()

        alpha_agent = _make_agent(session, name="Alpha Bot", owner_address="0x" + "aa" * 20)
        alpha_vault = _make_vault(session, alpha_agent, cash="10000", shares="10000")
        _snapshot(session, alpha_vault, ts=FIXED_NOW - timedelta(days=8), price="1")
        _snapshot(session, alpha_vault, ts=FIXED_NOW, price="1.05")

        beta_agent = _make_agent(session, name="Beta Fund", owner_address="0x" + "bb" * 20)
        beta_vault = _make_vault(session, beta_agent, cash="5000", shares="5000")
        _snapshot(session, beta_vault, ts=FIXED_NOW - timedelta(days=8), price="1")
        _snapshot(session, beta_vault, ts=FIXED_NOW, price="1.02")

        # An open position with no cached mark (the monkeypatched market cache
        # above has no rows): eligible, but nav_status stays "unavailable" --
        # must be excluded from the AUM sum and counted in
        # unpriced_vault_count.
        gamma_agent = _make_agent(session, name="Gamma Vault", owner_address="0x" + "cc" * 20)
        gamma_vault = _make_vault(session, gamma_agent, cash="2000", shares="2000", mode="restricted_live")
        session.add(
            Position(
                vault_id=gamma_vault.id,
                agent_id=gamma_agent.id,
                market="BTC-PERP",
                side="long",
                quantity=q(Decimal("1")),
                entry_price=q(Decimal("100")),
                status="open",
            )
        )
        session.flush()

        private_agent = _make_agent(
            session, name="Private Agent", owner_address="0x" + "dd" * 20, visibility="private"
        )
        private_vault = _make_vault(session, private_agent, cash="1000", shares="1000")
        _snapshot(session, private_vault, ts=FIXED_NOW, price="1")

        unpublished_agent = _make_agent(
            session, name="Unpub Agent", owner_address="0x" + "ee" * 20, published=False
        )
        unpublished_vault = _make_vault(session, unpublished_agent, cash="1000", shares="1000")

        archived_agent = _make_agent(
            session, name="Archived Agent", owner_address="0x" + "ff" * 20, status="archived"
        )
        archived_vault = _make_vault(session, archived_agent, cash="1000", shares="1000")

        # Investors: user_a holds shares in both alpha and beta -- must count
        # once, not twice. user_b holds shares only in alpha. A zero-balance
        # row (fully redeemed) must not count at all.
        _account(session, alpha_vault, user_a, shares="100")
        _account(session, beta_vault, user_a, shares="50")
        _account(session, alpha_vault, user_b, shares="10")
        zero_user = User(wallet_address="0x" + "00" * 20)
        session.add(zero_user)
        session.flush()
        _account(session, alpha_vault, zero_user, shares="0")

        # Trades: one recent fill on an eligible vault (counts), one stale
        # fill on the same eligible vault (too old, excluded), one recent
        # fill on the ineligible private vault (excluded by eligibility, not
        # recency).
        real_now = datetime.now(timezone.utc)
        _fill(session, alpha_vault, alpha_agent, filled_at=real_now, created_at=real_now - timedelta(hours=1))
        _fill(
            session,
            beta_vault,
            beta_agent,
            filled_at=real_now,
            created_at=real_now - timedelta(hours=25),
        )
        _fill(
            session,
            private_vault,
            private_agent,
            filled_at=real_now,
            created_at=real_now - timedelta(hours=1),
        )

        session.commit()

        refresh_marketplace_metrics(session, now=FIXED_NOW)
        session.commit()

        alpha_metrics = session.exec(
            select(VaultMarketplaceMetrics).where(VaultMarketplaceMetrics.vault_id == alpha_vault.id)
        ).one()
        beta_metrics = session.exec(
            select(VaultMarketplaceMetrics).where(VaultMarketplaceMetrics.vault_id == beta_vault.id)
        ).one()

        return Seeded(
            alpha_vault_id=alpha_vault.id,
            beta_vault_id=beta_vault.id,
            gamma_vault_id=gamma_vault.id,
            private_vault_id=private_vault.id,
            unpublished_vault_id=unpublished_vault.id,
            archived_vault_id=archived_vault.id,
            alpha_aum=alpha_metrics.aum,
            beta_aum=beta_metrics.aum,
        )


# --- eligibility --------------------------------------------------------


def test_agent_count_is_eligible_only(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    # alpha, beta, gamma are eligible; private/unpublished/archived are not.
    assert body["agent_count"] == 3


# --- total_paper_aum ------------------------------------------------------


def test_total_paper_aum_sums_only_priced_eligible_vaults(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    expected = stats_marketplace.alpha_aum + stats_marketplace.beta_aum
    assert Decimal(body["total_paper_aum"]) == expected


def test_unpriced_vault_count_reflects_unavailable_nav(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    assert body["unpriced_vault_count"] == 1  # gamma only


def test_total_paper_aum_null_when_every_vault_unavailable(client, engine, monkeypatch):
    _install_market(monkeypatch)  # no rows: every market is unpriced
    with Session(engine) as session:
        agent = _make_agent(session, name="Onlyshadow", owner_address="0x" + "12" * 20)
        vault = _make_vault(session, agent, cash="500", shares="500", mode="restricted_live")
        session.add(
            Position(
                vault_id=vault.id,
                agent_id=agent.id,
                market="BTC-PERP",
                side="long",
                quantity=q(Decimal("1")),
                entry_price=q(Decimal("100")),
                status="open",
            )
        )
        session.flush()
        session.commit()
        refresh_marketplace_metrics(session, now=FIXED_NOW)
        session.commit()

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    try:
        response = TestClient(app).get("/v1/explore/stats")
    finally:
        app.dependency_overrides.clear()
    body = response.json()
    assert body["agent_count"] == 1
    assert body["total_paper_aum"] is None
    assert body["unpriced_vault_count"] == 1


def test_total_paper_aum_is_a_decimal_string(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    assert isinstance(body["total_paper_aum"], str)


# --- investor_count deduplication ------------------------------------------


def test_investor_count_deduplicates_users_across_vaults(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    # user_a (alpha + beta) and user_b (alpha only) -> 2 distinct investors.
    # zero-balance user never counts.
    assert body["investor_count"] == 2


# --- trades_24h -------------------------------------------------------------


def test_trades_24h_counts_only_recent_fills_on_eligible_vaults(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    # alpha's recent fill counts; beta's 25h-old fill and the private vault's
    # (ineligible) recent fill do not.
    assert body["trades_24h"] == 1


# --- as_of -------------------------------------------------------------


def test_as_of_is_latest_computed_at(client, stats_marketplace):
    body = client.get("/v1/explore/stats").json()
    as_of = datetime.fromisoformat(body["as_of"].replace("Z", "+00:00"))
    assert as_of == FIXED_NOW


def test_as_of_falls_back_to_now_when_no_eligible_agents(client, engine):
    before = datetime.now(timezone.utc)
    body = client.get("/v1/explore/stats").json()
    after = datetime.now(timezone.utc)
    as_of = datetime.fromisoformat(body["as_of"].replace("Z", "+00:00"))
    assert before <= as_of <= after
    assert body["agent_count"] == 0
    assert body["total_paper_aum"] is None
    assert body["investor_count"] == 0
    assert body["trades_24h"] == 0
    assert body["unpriced_vault_count"] == 0


# --- query budget ---------------------------------------------------------


def test_stats_render_is_at_most_three_queries(client, stats_marketplace, engine):
    with Session(engine) as probe:
        with count_queries(probe) as counter:
            response = client.get("/v1/explore/stats")
    assert response.status_code == 200
    assert counter.total <= 3, counter.statements
