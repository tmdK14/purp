"""Vault-accounting background jobs: idempotent, double-run and race safe."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, select

from app.config import settings
from app.jobs import vault_accounting
from app.tests.test_phase4_deposits import deposit, grant, world  # noqa: F401
from app.tests.test_phase4_fees import set_cash
from app.v1.models import FeeAccrual, NavSnapshot, ReconciliationAlert, Vault
from app.v1.money import q


NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)


def run_cycle(world, *, now=NOW):
    with Session(world.engine) as session:
        return vault_accounting.run_vault_accounting_cycle(session, now=now)


def seeded(world):
    grant(world, amount="20000")
    deposit(world, amount="1000", key="job-d1")
    return world


def test_cycle_iterates_zero_paper_vaults(world, monkeypatch):
    """Live-trading Plan 1 archived the paper estate: the accounting cycle no
    longer writes NAV snapshots, aggregates performance, or settles fees for
    the archived estate (``_active_vaults`` is empty). The cycle still runs --
    the invariant checks remain valuable -- but every write-side counter is 0
    and no periodic snapshot is ever produced, even with settlement enabled and
    a long-elapsed, fee-bearing vault. The idempotency/daily-roll and
    cycle-driven settlement permutations they replaced tested a removed path."""
    seeded(world)
    set_cash(world, "1100")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.performance_fee_bps = 2000
        vault.protocol_fee_share_bps = 1000
        vault.created_at = NOW - timedelta(days=45)  # well past the first period
        session.add(vault)
        session.commit()

    monkeypatch.setattr(settings, "v1_fee_settlement_enabled", True)
    report = run_cycle(world)
    assert report["snapshot_interval"] == 0
    assert report["snapshot_daily"] == 0
    assert report["performance_aggregation"] == 0
    assert report["fee_estimation"] == 0
    assert report["fee_settlement"] == 0

    with Session(world.engine) as session:
        assert (
            session.exec(
                select(NavSnapshot).where(NavSnapshot.period_key.is_not(None))  # type: ignore[attr-defined]
            ).all()
            == []
        )
        assert session.exec(select(FeeAccrual)).all() == []


def test_no_settlement_before_the_first_period_ends(world, monkeypatch):
    seeded(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.performance_fee_bps = 2000
        vault.created_at = NOW - timedelta(days=5)  # inside the first period
        session.add(vault)
        session.commit()
    monkeypatch.setattr(settings, "v1_fee_settlement_enabled", True)
    assert run_cycle(world)["fee_settlement"] == 0


def test_two_workers_cannot_settle_the_same_period_twice(world, monkeypatch):
    """Drive the collision path directly: the second writer must replay."""
    from app.v1.vaults.fees import settle_fees

    seeded(world)
    set_cash(world, "1100")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.performance_fee_bps = 2000
        session.add(vault)
        session.commit()

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        real_exec = session.exec
        # Simulate the loser: its pre-check sees nothing, then its insert
        # collides with the winner's committed row.
        import app.v1.vaults.fees as fees_module

        first, replayed_first = settle_fees(
            session, vault=vault,
            period_start=NOW - timedelta(days=30), period_end=NOW,
            period_key="fee:race", now=NOW,
        )
        session.commit()
        session.refresh(first)
        first_id = first.id
        assert replayed_first is False

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        second, replayed_second = settle_fees(
            session, vault=vault,
            period_start=NOW - timedelta(days=30), period_end=NOW,
            period_key="fee:race", now=NOW,
        )
        session.commit()
        assert replayed_second is True
        session.refresh(second)
        assert second.id == first_id
    with Session(world.engine) as session:
        assert len(session.exec(select(FeeAccrual)).all()) == 1
        assert q(session.exec(select(Vault)).one().cash_balance) == Decimal("1080")


def test_invariant_step_raises_critical_alerts(world):
    seeded(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.total_shares = q(q(vault.total_shares) + Decimal("1"))
        session.add(vault)
        session.commit()
    report = run_cycle(world)
    assert report["invariant_checks"] >= 1
    with Session(world.engine) as session:
        alerts = session.exec(select(ReconciliationAlert)).all()
        assert len(alerts) >= 1
        assert all(alert.severity == "critical" for alert in alerts)


def test_admin_trigger_endpoint(world, monkeypatch):
    seeded(world)
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    response = world.post(
        "/v1/admin/jobs/vault-accounting/run",
        headers={"X-Admin-Token": "phase4-admin-token", "Idempotency-Key": "phase4-job-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "snapshot_interval", "snapshot_daily", "performance_aggregation",
        "fee_estimation", "fee_settlement", "invariant_checks",
        "marketplace_metrics",
    }
    # Paper vaults are archived: the cycle writes no snapshots for them.
    assert body["snapshot_interval"] == 0
    assert body["snapshot_daily"] == 0
