"""``refresh_marketplace_metrics``: eligibility, upsert idempotency, scores.

Every score is pinned by hand-computed values so a formula regression fails
loudly rather than silently reordering the marketplace.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app.models import StrategyAgent
from app.services import queries
from app.v1.models import NavSnapshot, Position, Vault, VaultAccount, VaultMarketplaceMetrics
from app.v1.money import add, div, dln, mul, q
from app.v1.vaults.marketplace_metrics import refresh_marketplace_metrics

from app.tests.conftest import count_queries


FIXED_NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
_counter = count(1)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def market_row(market="BTC-PERP", *, price="100") -> dict:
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


def install_market(monkeypatch, *rows: dict) -> None:
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


def make_agent_and_vault(
    session,
    *,
    cash="1000",
    shares="1000",
    vault_created_at=FIXED_NOW - timedelta(days=30),
    agent_status="paper",
    published=True,
    visibility="public",
    link_vault=True,
    vault_status="active",
    deposits_enabled=True,
) -> Vault:
    agent = StrategyAgent(
        owner_address="0x" + "a1" * 20,
        owner_wallet_address="0x" + "a1" * 20,
        name=f"Agent {next(_counter)}",
        slug=f"agent-{next(_counter)}",
        status=agent_status,
        visibility=visibility,
        published_at=FIXED_NOW - timedelta(days=60) if published else None,
    )
    session.add(agent)
    session.flush()

    vault = Vault(
        agent_id=agent.id,
        name=f"Vault {agent.id}",
        mode="paper",
        status=vault_status,
        cash_balance=q(Decimal(cash)),
        total_shares=q(Decimal(shares)),
        share_price=q(Decimal("1")),
        high_water_mark=q(Decimal("1")),
        performance_fee_bps=0,
        deposits_enabled=deposits_enabled,
        created_at=vault_created_at,
        updated_at=vault_created_at,
    )
    session.add(vault)
    session.flush()

    if link_vault:
        agent.vault_id = vault.id
        session.add(agent)
        session.flush()

    return vault


def add_snapshot(session, vault, *, ts, price, status="complete") -> NavSnapshot:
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


def fetch(session, vault: Vault) -> VaultMarketplaceMetrics:
    return session.get(VaultMarketplaceMetrics, vault.id)


# --- eligibility and upsert --------------------------------------------------


def test_refresh_creates_row_per_eligible_vault(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(session)

    n = refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert n >= 1
    assert row is not None
    assert row.mode == "paper"
    assert row.share_price is not None


def test_ineligible_agents_produce_no_row(session, monkeypatch):
    install_market(monkeypatch, market_row())
    archived = make_agent_and_vault(session, agent_status="archived")
    unpublished = make_agent_and_vault(session, published=False)
    private = make_agent_and_vault(session, visibility="private")

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    assert fetch(session, archived) is None
    assert fetch(session, unpublished) is None
    assert fetch(session, private) is None


def test_refresh_is_idempotent_upsert(session, monkeypatch):
    install_market(monkeypatch, market_row())
    make_agent_and_vault(session)

    refresh_marketplace_metrics(session, now=FIXED_NOW)
    refresh_marketplace_metrics(session, now=FIXED_NOW)

    rows = session.exec(select(VaultMarketplaceMetrics)).all()
    assert len({r.vault_id for r in rows}) == len(rows)


def test_no_per_vault_loop_queries_for_counts(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vaults = [make_agent_and_vault(session) for _ in range(3)]
    for vault in vaults:
        session.add(VaultAccount(vault_id=vault.id, user_id=1, share_balance=q(Decimal("10"))))
    session.flush()

    with count_queries(session) as counter:
        refresh_marketplace_metrics(session, now=FIXED_NOW)

    # Batch queries (eligibility join, investor counts, latest-snapshot,
    # risk limits, profile versions, deployments) do not scale with vault
    # count; per-vault compute_nav/compute_performance calls do. Three
    # vaults must not multiply the fixed batch-query overhead threefold.
    assert counter.total < 40


# --- unavailable NAV, never zero ---------------------------------------------


def test_unavailable_nav_marks_status_not_zero(session, monkeypatch):
    install_market(monkeypatch)  # no rows: every market is unpriced
    vault = make_agent_and_vault(session)
    session.add(
        Position(
            vault_id=vault.id, agent_id=vault.agent_id, market="BTC-PERP", side="long",
            quantity=q(Decimal("1")), entry_price=q(Decimal("100")), status="open",
        )
    )
    session.flush()

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.nav_status == "unavailable"
    assert row.aum is None
    assert row.share_price is None


# --- trending score: adoption and freshness, not raw return -----------------


def test_trending_score_is_not_raw_return_ordering(session, monkeypatch):
    install_market(monkeypatch, market_row())

    vault_a = make_agent_and_vault(session, cash="1", shares="1")  # tiny AUM
    add_snapshot(session, vault_a, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, vault_a, ts=FIXED_NOW, price="140")  # +40% 7d

    vault_b = make_agent_and_vault(session, cash="100000", shares="100000")  # large AUM
    add_snapshot(session, vault_b, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, vault_b, ts=FIXED_NOW, price="105")  # +5% 7d

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row_a = fetch(session, vault_a)
    row_b = fetch(session, vault_b)
    assert row_a.return_7d == Decimal("0.4")
    assert row_b.return_7d == Decimal("0.05")
    assert row_a.trending_score is not None and row_b.trending_score is not None
    assert row_b.trending_score > row_a.trending_score


def test_trending_score_null_without_return_7d(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(session)  # no NAV snapshot history at all

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    assert fetch(session, vault).trending_score is None


# --- risk-adjusted score: age gate -------------------------------------------


def test_young_vault_has_null_risk_adjusted_score(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(
        session, vault_created_at=FIXED_NOW - timedelta(days=1)
    )
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=31), price="100")
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=20), price="105")
    add_snapshot(session, vault, ts=FIXED_NOW, price="110")

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.return_30d is not None
    assert row.volatility_30d is not None
    assert row.risk_adjusted_score is None


def test_mature_vault_gets_a_risk_adjusted_score(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(
        session, vault_created_at=FIXED_NOW - timedelta(days=60)
    )
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=31), price="100")
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=20), price="105")
    add_snapshot(session, vault, ts=FIXED_NOW, price="110")

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.risk_adjusted_score is not None


# --- investor count batches, never per-vault ---------------------------------


def test_investor_count_reflects_positive_share_balances(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(session)
    session.add(VaultAccount(vault_id=vault.id, user_id=1, share_balance=q(Decimal("5"))))
    session.add(VaultAccount(vault_id=vault.id, user_id=2, share_balance=q(Decimal("0"))))
    session.flush()

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    assert fetch(session, vault).investor_count == 1


# --- job cycle wiring ---------------------------------------------------------


def test_job_cycle_runs_marketplace_metrics_idempotently(session, monkeypatch):
    from app.jobs import vault_accounting

    install_market(monkeypatch, market_row())
    make_agent_and_vault(session)
    session.commit()

    first = vault_accounting.marketplace_metrics_refresh(session, now=FIXED_NOW)
    session.commit()
    second = vault_accounting.marketplace_metrics_refresh(session, now=FIXED_NOW)
    session.commit()

    assert first >= 1
    assert second == first
    rows = session.exec(select(VaultMarketplaceMetrics)).all()
    assert len({r.vault_id for r in rows}) == len(rows)


# --- boundary constants: clamp, volatility floor, freshness cutoff ----------
#
# These pin the exact numeric constants the formula module documents. Each
# expected value is derived independently with the generic `q`/`mul`/`add`/
# `dln` primitives from `app.v1.money` -- never by importing the formula's own
# constants or private helpers -- so a wrong constant in the implementation
# (a different clamp bound, floor, or cutoff) fails the assertion instead of
# silently agreeing with itself.


def test_return_7d_clamps_to_positive_bound_exactly(session, monkeypatch):
    install_market(monkeypatch, market_row())

    over = make_agent_and_vault(session, cash="1000", shares="1000")
    add_snapshot(session, over, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, over, ts=FIXED_NOW, price="160")  # +60% 7d -> clamps

    at_bound = make_agent_and_vault(session, cash="1000", shares="1000")
    add_snapshot(session, at_bound, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, at_bound, ts=FIXED_NOW, price="150")  # +50% 7d -> at bound

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row_over = fetch(session, over)
    row_at_bound = fetch(session, at_bound)
    assert row_over.return_7d == Decimal("0.6")
    assert row_at_bound.return_7d == Decimal("0.5")
    # A wrong clamp bound (or an inverted comparison) would make these differ.
    assert row_over.trending_score == row_at_bound.trending_score


def test_return_7d_clamps_to_negative_bound_exactly(session, monkeypatch):
    install_market(monkeypatch, market_row())

    under = make_agent_and_vault(session, cash="1000", shares="1000")
    add_snapshot(session, under, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, under, ts=FIXED_NOW, price="40")  # -60% 7d -> clamps

    at_bound = make_agent_and_vault(session, cash="1000", shares="1000")
    add_snapshot(session, at_bound, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, at_bound, ts=FIXED_NOW, price="50")  # -50% 7d -> at bound

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row_under = fetch(session, under)
    row_at_bound = fetch(session, at_bound)
    assert row_under.return_7d == Decimal("-0.6")
    assert row_at_bound.return_7d == Decimal("-0.5")
    assert row_under.trending_score == row_at_bound.trending_score


def test_volatility_floor_engages_below_0_005(session, monkeypatch):
    """A near-zero-variance price series must use the 0.005 floor, not the
    (much smaller) actual volatility, as the risk-adjusted-score divisor."""
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(session, vault_created_at=FIXED_NOW - timedelta(days=60))
    # Anchor for return_30d, 31 days back.
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=31), price="100")
    # Two more days with a near-flat price: daily returns are both ~0.0001,
    # so sample stdev annualized by sqrt(365) is far below the 0.005 floor.
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=1), price="100.01")
    add_snapshot(session, vault, ts=FIXED_NOW, price="100.02")

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.volatility_30d is not None
    assert row.volatility_30d < Decimal("0.005")
    assert row.risk_adjusted_score is not None
    # A wrong floor constant would change this divisor and fail the equality.
    assert row.risk_adjusted_score == q(div(row.return_30d, Decimal("0.005")))


def test_freshness_is_full_under_two_hour_cutoff(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(session)
    latest_ts = FIXED_NOW - timedelta(minutes=119)
    add_snapshot(session, vault, ts=latest_ts - timedelta(days=7), price="100")
    add_snapshot(session, vault, ts=latest_ts, price="140")  # +40% 7d, well inside clamp

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.return_7d == Decimal("0.4")
    assert row.aum is not None
    log_term = dln(q(add(Decimal(1), row.aum)))
    expected = q(mul(mul(Decimal("0.4"), log_term), Decimal("1")))
    assert row.trending_score == expected


def test_freshness_is_stale_at_two_hour_one_minute(session, monkeypatch):
    install_market(monkeypatch, market_row())
    vault = make_agent_and_vault(session)
    latest_ts = FIXED_NOW - timedelta(minutes=121)
    add_snapshot(session, vault, ts=latest_ts - timedelta(days=7), price="100")
    add_snapshot(session, vault, ts=latest_ts, price="140")  # +40% 7d, well inside clamp

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.return_7d == Decimal("0.4")
    assert row.aum is not None
    log_term = dln(q(add(Decimal(1), row.aum)))
    expected = q(mul(mul(Decimal("0.4"), log_term), Decimal("0.5")))
    assert row.trending_score == expected


# --- trending_score NULL conditions -------------------------------------------


def test_trending_score_is_null_when_nav_unavailable(session, monkeypatch):
    """Brief: NULL when return_7d is NULL. aum being None (NAV unavailable, e.g.
    a stale mark) also NULLs it -- documented in the module docstring next to
    the formula -- because the formula needs `ln(1 + aum)` and aum must never
    be zero-substituted just to keep the score defined."""
    install_market(monkeypatch)  # no rows: every market is unpriced
    vault = make_agent_and_vault(session)
    add_snapshot(session, vault, ts=FIXED_NOW - timedelta(days=8), price="100")
    add_snapshot(session, vault, ts=FIXED_NOW, price="140")
    session.add(
        Position(
            vault_id=vault.id, agent_id=vault.agent_id, market="BTC-PERP", side="long",
            quantity=q(Decimal("1")), entry_price=q(Decimal("100")), status="open",
        )
    )
    session.flush()

    refresh_marketplace_metrics(session, now=FIXED_NOW)

    row = fetch(session, vault)
    assert row.return_7d == Decimal("0.4"), "return_7d must be available for this to test aum, not return_7d"
    assert row.nav_status == "unavailable"
    assert row.aum is None
    assert row.trending_score is None
