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


def test_cycle_is_idempotent_at_the_same_instant(world):
    seeded(world)
    first = run_cycle(world)
    second = run_cycle(world)
    assert first["snapshot_interval"] == 1
    assert first["snapshot_daily"] == 1
    assert second["snapshot_interval"] == 0
    assert second["snapshot_daily"] == 0
    assert second["invariant_checks"] == 0

    with Session(world.engine) as session:
        periodic = session.exec(
            select(NavSnapshot).where(NavSnapshot.period_key.is_not(None))  # type: ignore[attr-defined]
        ).all()
        assert len(periodic) == 2  # one interval + one day boundary


def test_daily_snapshot_rolls_with_the_utc_day(world):
    seeded(world)
    run_cycle(world, now=NOW)
    report = run_cycle(world, now=NOW + timedelta(days=1))
    assert report["snapshot_daily"] == 1
    with Session(world.engine) as session:
        days = session.exec(
            select(NavSnapshot.period_key).where(
                NavSnapshot.trigger == "day_boundary"
            )
        ).all()
        assert sorted(days) == ["day:2026-07-24", "day:2026-07-25"]


def test_fee_settlement_respects_the_flag(world, monkeypatch):
    seeded(world)
    set_cash(world, "1100")
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.performance_fee_bps = 2000
        vault.protocol_fee_share_bps = 1000
        vault.created_at = NOW - timedelta(days=45)
        session.add(vault)
        session.commit()

    monkeypatch.setattr(settings, "v1_fee_settlement_enabled", False)
    assert run_cycle(world)["fee_settlement"] == 0

    monkeypatch.setattr(settings, "v1_fee_settlement_enabled", True)
    first = run_cycle(world)
    second = run_cycle(world)
    assert first["fee_settlement"] == 1
    assert second["fee_settlement"] == 0

    with Session(world.engine) as session:
        accruals = session.exec(select(FeeAccrual)).all()
        assert len(accruals) == 1
        assert accruals[0].period_key == "fee:0"
        assert q(accruals[0].gross_performance_fee) == Decimal("20")
        vault = session.exec(select(Vault)).one()
        assert q(vault.cash_balance) == Decimal("1080")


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
    assert body["snapshot_interval"] == 1
