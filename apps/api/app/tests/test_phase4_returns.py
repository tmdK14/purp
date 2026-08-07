"""Share-price-derived performance metrics, hand-computed.

Seeded series (UTC daily closes): 1.00 -> 1.10 -> 0.99 -> 1.155

    daily returns: +0.10, -0.10, +0.166666666666666667
    all-time: +15.5%; max drawdown -10% (0.99 against the 1.10 peak);
    current drawdown 0 (1.155 is the new peak);
    best day +16.66...67%, worst day -10%.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents for FK resolution
from app.v1.models import NavSnapshot, Order, Position, Vault
from app.v1.money import add, div, dsqrt, mul, q, sub
from app.v1.vaults import returns


DAY4 = datetime(2026, 7, 24, 23, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def make_vault(session, **overrides) -> Vault:
    values = dict(
        agent_id=1, name="perf-vault", mode="restricted_live", status="active",
        created_at=DAY4 - timedelta(days=10),
    )
    values.update(overrides)
    vault = Vault(**values)
    session.add(vault)
    session.flush()
    return vault


def snapshot(session, vault, *, price, days_ago, status="complete",
             gross_exposure="0", net_assets=None):
    price = q(Decimal(price))
    row = NavSnapshot(
        vault_id=vault.id,
        timestamp=DAY4 - timedelta(days=days_ago),
        trigger="day_boundary" if days_ago else "interval",
        status=status,
        share_price=price,
        net_assets=q(Decimal(net_assets)) if net_assets is not None else price,
        gross_exposure=q(Decimal(gross_exposure)),
        total_shares=q(Decimal("1")),
    )
    session.add(row)
    session.flush()
    return row


def seed_series(session, vault):
    snapshot(session, vault, price="1.00", days_ago=3)
    snapshot(session, vault, price="1.10", days_ago=2)
    snapshot(session, vault, price="0.99", days_ago=1)
    snapshot(session, vault, price="1.155", days_ago=0)


def test_price_metrics_hand_computed(session):
    vault = make_vault(session)
    seed_series(session, vault)

    perf = returns.compute_performance(session, vault, now=DAY4)

    assert perf.return_all_time == Decimal("0.155")
    assert perf.return_24h == q(sub(div(Decimal("1.155"), Decimal("0.99")), Decimal(1)))
    # Only 3 days of history exist: there is no observation at or before the
    # 7d/30d cutoffs, so those windows are honestly unavailable, not guessed.
    assert perf.return_7d is None
    assert perf.return_30d is None
    assert perf.current_drawdown == Decimal("0")
    assert perf.max_drawdown == Decimal("-0.1")   # 0.99 / 1.10 - 1
    assert perf.best_day == Decimal("0.166666666666666667")
    assert perf.worst_day == Decimal("-0.1")
    assert perf.vault_age_seconds == 10 * 86400
    assert perf.calculation_version == 1


def test_volatility_matches_an_independent_derivation(session):
    vault = make_vault(session)
    seed_series(session, vault)

    perf = returns.compute_performance(session, vault, now=DAY4)

    # Independent step-by-step derivation with the same quantization rules.
    r = [
        q(sub(div(Decimal("1.10"), Decimal("1.00")), Decimal(1))),
        q(sub(div(Decimal("0.99"), Decimal("1.10")), Decimal(1))),
        q(sub(div(Decimal("1.155"), Decimal("0.99")), Decimal(1))),
    ]
    mean = q(div(q(add(q(add(r[0], r[1])), r[2])), Decimal(3)))
    squares = Decimal(0)
    for value in r:
        deviation = q(sub(value, mean))
        squares = q(add(squares, q(mul(deviation, deviation))))
    variance = q(div(squares, Decimal(2)))          # sample stdev, n - 1
    expected = q(mul(dsqrt(variance), dsqrt(Decimal(365))))
    assert perf.volatility == expected
    assert perf.volatility > 0


def test_unavailable_snapshots_never_enter_the_series(session):
    vault = make_vault(session)
    seed_series(session, vault)
    snapshot(session, vault, price="0", days_ago=0, status="unavailable")

    perf = returns.compute_performance(session, vault, now=DAY4)
    assert perf.return_all_time == Decimal("0.155")  # the 0 close is invisible


def test_missing_history_is_null_not_zero(session):
    vault = make_vault(session)
    perf = returns.compute_performance(session, vault, now=DAY4)
    assert perf.return_24h is None
    assert perf.return_all_time is None
    assert perf.max_drawdown is None
    assert perf.volatility is None
    assert perf.best_day is None
    assert perf.win_rate is None
    assert perf.trade_count == 0


def test_single_snapshot_yields_null_price_metrics(session):
    vault = make_vault(session)
    snapshot(session, vault, price="1.00", days_ago=0)
    perf = returns.compute_performance(session, vault, now=DAY4)
    assert perf.return_24h is None       # no earlier observation in the window
    assert perf.return_all_time == Decimal("0")  # price vs itself
    assert perf.volatility is None       # one close, no returns


def test_a_deposit_between_snapshots_changes_nothing(session):
    """Flow-invariance: mint moves share count, never the price series."""
    vault = make_vault(session)
    seed_series(session, vault)
    before = returns.compute_performance(session, vault, now=DAY4)

    # A deposit doubles the vault: shares 1 -> 2, NAV 1.155 -> 2.31, price flat.
    snapshot(session, vault, price="1.155", days_ago=0, net_assets="2.31")

    after = returns.compute_performance(session, vault, now=DAY4)
    assert after.return_all_time == before.return_all_time
    assert after.max_drawdown == before.max_drawdown
    assert after.best_day == before.best_day
    assert after.volatility == before.volatility


def test_win_rate_and_profit_factor(session):
    vault = make_vault(session)
    for index, realized in enumerate(("10", "-4", "6", "-2", "0")):
        session.add(
            Position(
                vault_id=vault.id, agent_id=1, market=f"M{index}-PERP", side="long",
                quantity=q(Decimal("0")), entry_price=q(Decimal("100")),
                mark_price=q(Decimal("100")), notional=q(Decimal("0")),
                status="closed", realized_pnl=q(Decimal(realized)),
            )
        )
    session.flush()
    perf = returns.compute_performance(session, vault, now=DAY4)
    assert perf.win_rate == Decimal("0.4")            # 2 of 5
    assert perf.profit_factor == q(div(Decimal("16"), Decimal("6")))


def test_leverage_and_trade_count(session):
    vault = make_vault(session)
    snapshot(session, vault, price="1.00", days_ago=2, gross_exposure="2.0")   # 2x
    snapshot(session, vault, price="1.00", days_ago=1, gross_exposure="1.0")   # 1x
    for index in range(3):
        session.add(
            Order(
                trade_intent_id=1, vault_id=vault.id, agent_id=1,
                market="BTC-PERP", side="long", order_type="market",
                status="filled" if index < 2 else "cancelled",
            )
        )
    session.flush()
    perf = returns.compute_performance(session, vault, now=DAY4)
    assert perf.average_leverage == Decimal("1.5")
    assert perf.peak_leverage == Decimal("2")
    assert perf.trade_count == 2
