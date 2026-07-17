"""Retention / janitor tests.

Context: production wedged for ~20h because market_alerts was never pruned, the
volume filled, and collect_once then raised DiskFull *before* the prune that would
have freed it could run. These tests pin the three properties that failure needed.

NOTE: these run on SQLite, like the rest of the suite. That is exactly how the
missing subquery alias in prune_snapshots reached production and silently failed
on Postgres for its entire life — SQLite accepts the unaliased form. The SQL-shape
test below is the cheap stand-in for a real Postgres run in CI.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import Market, MarketAlert, MarketSnapshot, Venue
from app.services.retention import (
    prune_alerts_by_age,
    prune_snapshots,
    prune_snapshots_by_age,
    run_retention,
    vacuum,
)


def _utc(**kw) -> datetime:
    return datetime.now(timezone.utc) - timedelta(**kw)


@pytest.fixture()
def engine():
    # File-less shared engine; VACUUM works on SQLite in-memory too.
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        s.add(Venue(name="Bybit", slug="bybit"))
        s.commit()
        s.add(Market(venue_id=1, symbol="BTCUSDT", base_asset="BTC"))
        s.add(Market(venue_id=1, symbol="ETHUSDT", base_asset="ETH"))
        s.commit()
    return eng


def test_alerts_are_pruned_by_age(engine):
    """The regression that filled the disk: alerts had no retention at all."""
    with Session(engine) as s:
        s.add(MarketAlert(market_id=1, alert_type="Hot", timestamp=_utc(hours=30)))
        s.add(MarketAlert(market_id=1, alert_type="Hot", timestamp=_utc(hours=13)))
        s.add(MarketAlert(market_id=1, alert_type="Hot", timestamp=_utc(minutes=5)))
        s.commit()

        removed = prune_alerts_by_age(s, keep_hours=12)

        assert removed == 2
        remaining = s.exec(select(MarketAlert)).all()
        assert len(remaining) == 1


def test_alert_retention_of_zero_keeps_everything(engine):
    with Session(engine) as s:
        s.add(MarketAlert(market_id=1, alert_type="Hot", timestamp=_utc(days=400)))
        s.commit()
        assert prune_alerts_by_age(s, keep_hours=0) == 0
        assert len(s.exec(select(MarketAlert)).all()) == 1


def test_snapshots_pruned_by_age(engine):
    with Session(engine) as s:
        s.add(MarketSnapshot(market_id=1, timestamp=_utc(days=5), mark_price=1.0))
        s.add(MarketSnapshot(market_id=1, timestamp=_utc(hours=1), mark_price=2.0))
        s.commit()

        prune_snapshots_by_age(s, keep_days=2)

        rows = s.exec(select(MarketSnapshot)).all()
        assert [r.mark_price for r in rows] == [2.0]


def test_row_cap_keeps_newest_per_market(engine):
    """Guards the aliased subquery — the form that actually runs on Postgres."""
    with Session(engine) as s:
        for market_id in (1, 2):
            for i in range(10):
                s.add(
                    MarketSnapshot(
                        market_id=market_id,
                        timestamp=_utc(minutes=i),
                        mark_price=float(i),
                    )
                )
        s.commit()

        prune_snapshots(s, keep_per_market=3)

        for market_id in (1, 2):
            rows = s.exec(
                select(MarketSnapshot).where(MarketSnapshot.market_id == market_id)
            ).all()
            # Newest three (smallest minutes-ago) survive, per market independently.
            assert sorted(r.mark_price for r in rows) == [0.0, 1.0, 2.0]


def test_row_cap_subquery_is_aliased():
    """Postgres rejects an unaliased subquery in FROM; SQLite does not.

    The production bug was invisible to every other test in this suite for that
    reason, so assert on the SQL text itself until CI runs a real Postgres.
    """
    import inspect

    from app.services import retention

    sql = inspect.getsource(retention.prune_snapshots)
    assert ") AS ranked" in sql, "inner subquery must be aliased or Postgres errors"


def test_run_retention_continues_after_a_failing_stage(engine, monkeypatch):
    """A broken stage must not stop the ones that free the space it needed."""
    from app.services import retention

    def boom(*_a, **_kw):
        raise RuntimeError("simulated DiskFull")

    monkeypatch.setattr(retention, "prune_alerts_by_age", boom)

    with Session(engine) as s:
        s.add(MarketSnapshot(market_id=1, timestamp=_utc(days=9), mark_price=1.0))
        s.commit()

        stats = run_retention(
            s, engine, keep_days=2, keep_per_market=1500, alert_keep_hours=12
        )

        assert any("simulated DiskFull" in e for e in stats["errors"])
        # The age prune still ran despite the earlier stage raising.
        assert stats["aged"] == 1
        assert s.exec(select(MarketSnapshot)).all() == []


def test_vacuum_runs_outside_a_transaction(engine):
    """Postgres refuses VACUUM inside a transaction block; assert it's callable."""
    vacuum(engine)  # must not raise
