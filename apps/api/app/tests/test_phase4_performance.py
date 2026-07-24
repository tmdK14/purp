"""Phase 4 read-path performance: bounded queries, capped series, fast metrics.

Thresholds are generous and documented; the point is catching an O(n) or
unbounded regression, not micro-benchmarking a laptop.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.tests.conftest import count_queries
from app.tests.test_phase4_deposits import auth, deposit, grant, world  # noqa: F401
from app.v1.models import NavSnapshot, Vault
from app.v1.money import q


BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def seed_history(world, *, snapshots=10000, transactions=200):
    grant(world, amount="20000")
    for index in range(min(transactions, 40)):
        deposit(world, amount="20", key=f"perf-{index}")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        rows = [
            NavSnapshot(
                vault_id=vault.id,
                timestamp=BASE + timedelta(minutes=30 * index),
                trigger="interval",
                share_price=q(Decimal("1") + Decimal(index % 100) / Decimal(10000)),
                net_assets=q(Decimal("1000")),
                gross_exposure=q(Decimal("500")),
                total_shares=q(Decimal("1000")),
            )
            for index in range(snapshots)
        ]
        session.add_all(rows)
        session.commit()


def test_portfolio_uses_a_bounded_query_count(world):
    seed_history(world, snapshots=2000, transactions=40)
    with Session(world.engine) as session:
        from app.v1.vaults import portfolio

        user_id = world.ids["user_id"]
        with count_queries(session) as counter:
            portfolio.portfolio_rows(session, user_id)
            portfolio.portfolio_balance(session, user_id)
        # accounts + vaults + snapshots + balance row = four bounded reads.
        assert counter.total <= 6, counter.statements


def test_nav_series_is_capped_and_fast(world):
    seed_history(world, snapshots=10000, transactions=1)
    started = time.perf_counter()
    response = world.get(f"/v1/vaults/{world.ids['vault_id']}/nav?interval=raw")
    elapsed = time.perf_counter() - started
    assert response.status_code == 200
    assert len(response.json()["points"]) == 500
    assert elapsed < 2.0, f"nav series took {elapsed:.3f}s"


def test_performance_endpoint_latency_is_bounded(world):
    seed_history(world, snapshots=4000, transactions=1)
    url = f"/v1/vaults/{world.ids['vault_id']}/performance"
    world.get(url)  # warm imports and caches
    samples = []
    for _ in range(20):
        started = time.perf_counter()
        response = world.get(url)
        samples.append(time.perf_counter() - started)
        assert response.status_code == 200
    samples.sort()
    p95 = samples[int(len(samples) * 0.95) - 1]
    # Generous ceiling: the endpoint reads a bounded series and aggregates in
    # Python; anything near a second means the bound broke.
    assert p95 < 1.0, f"p95 {p95:.3f}s over {len(samples)} runs"


def test_activity_pages_are_bounded(world):
    seed_history(world, snapshots=1, transactions=40)
    with Session(world.engine) as session:
        from app.v1.vaults import portfolio

        with count_queries(session) as counter:
            items, _cursor = portfolio.activity_page(
                session, world.ids["user_id"], cursor=None, limit=25
            )
        assert len(items) == 25
        assert counter.total <= 2, counter.statements
