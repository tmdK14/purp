"""Ledger-derived invariant checks: a clean world, then one corruption each.

Each test corrupts exactly one invariant and asserts exactly the named finding
appears -- and that ``raise_alerts`` records a critical alert row.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
import sqlalchemy
from sqlmodel import Session, select

from app.tests.conftest import assert_vault_invariants
from app.tests.test_phase4_deposits import deposit, grant, world  # noqa: F401
from app.tests.test_phase4_withdrawals import withdraw
from app.v1.models import (
    PaperBalance,
    PaperBalanceEntry,
    ReconciliationAlert,
    Vault,
    VaultAccount,
)
from app.v1.money import q
from app.v1.vaults import invariants


NOW = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)


def seeded(world):
    grant(world, amount="20000")
    deposit(world, amount="1000", key="d1")
    withdraw(world, shares="200", key="w1")
    return world


def findings_of(world, check: str | None = None):
    with Session(world.engine) as session:
        found = invariants.run_invariant_checks(session, now=NOW)
    if check is None:
        return found
    return [f for f in found if f.check == check]


def test_a_clean_world_has_no_findings(world):
    seeded(world)
    with Session(world.engine) as session:
        assert_vault_invariants(session)


def test_share_supply_mismatch_is_found(world):
    seeded(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.total_shares = q(q(vault.total_shares) + Decimal("1"))
        session.add(vault)
        session.commit()
    found = findings_of(world, "share_supply")
    assert len(found) == 1


def test_negative_share_balance_is_found(world):
    seeded(world)
    with Session(world.engine) as session:
        # The CHECK constraint blocks this corruption on any healthy database
        # (a dedicated assertion below pins that). The checker must still find
        # it on a database whose constraints were lost -- simulate one by
        # disabling SQLite's CHECK enforcement for the corrupting write.
        from sqlalchemy import text

        session.connection().exec_driver_sql("PRAGMA ignore_check_constraints = 1")
        session.connection().execute(
            text("UPDATE vault_accounts SET share_balance = '-1.000000000000000000'")
        )
        session.connection().exec_driver_sql("PRAGMA ignore_check_constraints = 0")
        session.commit()
    checks = {f.check for f in findings_of(world)}
    assert "share_nonnegative" in checks


def test_the_database_itself_rejects_a_negative_share_balance(world):
    import sqlalchemy.exc

    seeded(world)
    with Session(world.engine) as session:
        from sqlalchemy import text

        with pytest.raises(sqlalchemy.exc.IntegrityError):
            session.connection().execute(
                text("UPDATE vault_accounts SET share_balance = '-1.000000000000000000'")
            )
        session.rollback()


# The archived paper ledger refuses ORM writes, so these tests inject
# corruption with Core statements on the connection — modeling exactly what
# the invariant checks exist to detect: damage that arrived outside the
# application's guarded write paths.


def test_paper_ledger_mismatch_is_found(world):
    seeded(world)
    with Session(world.engine) as session:
        balance = session.exec(select(PaperBalance)).one()
        forged = q(q(balance.balance) + Decimal("5"))
        session.connection().execute(
            sqlalchemy.update(PaperBalance.__table__)
            .where(PaperBalance.__table__.c.id == balance.id)
            .values(balance=forged)
        )
        session.commit()
    found = findings_of(world, "paper_balance_ledger")
    assert len(found) == 1


def test_missing_deposit_debit_is_found(world):
    seeded(world)
    with Session(world.engine) as session:
        entry = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "deposit_debit"
            )
        ).one()
        session.connection().execute(
            sqlalchemy.delete(PaperBalanceEntry.__table__).where(
                PaperBalanceEntry.__table__.c.id == entry.id
            )
        )
        session.commit()
    checks = {f.check for f in findings_of(world)}
    assert "deposit_debited_once" in checks


def test_duplicate_withdrawal_credit_is_found(world):
    seeded(world)
    with Session(world.engine) as session:
        entry = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == "withdrawal_credit"
            )
        ).one()
        session.connection().execute(
            sqlalchemy.insert(PaperBalanceEntry.__table__).values(
                user_id=entry.user_id,
                entry_type="withdrawal_credit",
                amount=q(entry.amount),
                balance_after=q(entry.balance_after),
                reference_type=entry.reference_type,
                reference_id=entry.reference_id,
                idempotency_key="forged-duplicate",
                created_at=entry.created_at,
            )
        )
        session.commit()
    checks = {f.check for f in findings_of(world)}
    assert "withdrawal_credited_once" in checks


def test_vault_cash_mismatch_is_found(world):
    seeded(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.cash_balance = q(q(vault.cash_balance) + Decimal("10"))
        session.add(vault)
        session.commit()
    checks = {f.check for f in findings_of(world)}
    assert "vault_cash_ledger" in checks


def test_investor_value_mismatch_is_found(world, monkeypatch):
    """The value check exists to catch a *derivation* defect.

    With one healthy price path, ``share_price == NAV / shares`` is close to
    tautological, so this test simulates the defect the check guards against:
    a NAV result whose price no longer derives from its NAV (as a future
    formula change could silently cause). The checker must notice.
    """
    import dataclasses

    seeded(world)
    real_compute = invariants.compute_nav

    def skewed(session, vault, *, now):
        result = real_compute(session, vault, now=now)
        if not result.available:
            return result
        return dataclasses.replace(
            result, share_price=q(q(result.share_price) + Decimal("0.01"))
        )

    monkeypatch.setattr(invariants, "compute_nav", skewed)
    found = findings_of(world, "investor_value")
    assert len(found) == 1


def test_alerts_are_recorded_as_critical_rows(world):
    seeded(world)
    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.total_shares = q(q(vault.total_shares) + Decimal("1"))
        session.add(vault)
        session.commit()
    with Session(world.engine) as session:
        found = invariants.run_invariant_checks(session, now=NOW)
        alerts = invariants.raise_alerts(session, found)
        session.commit()
        assert len(alerts) >= 1
    with Session(world.engine) as session:
        rows = session.exec(select(ReconciliationAlert)).all()
        assert len(rows) >= 1
        assert all(row.severity == "critical" for row in rows)
        assert any(row.check_name == "share_supply" for row in rows)


def test_admin_endpoint_reports_and_optionally_raises(world, monkeypatch):
    from app.config import settings

    seeded(world)
    monkeypatch.setattr(settings, "admin_token", "phase4-admin-token")
    headers = {"X-Admin-Token": "phase4-admin-token"}

    clean = world.get("/v1/admin/accounting/invariants", headers=headers)
    assert clean.status_code == 200
    assert clean.json() == {"clean": True, "findings": []}

    with Session(world.engine) as session:
        vault = session.exec(select(Vault)).one()
        vault.total_shares = q(q(vault.total_shares) + Decimal("1"))
        session.add(vault)
        session.commit()

    dirty = world.get("/v1/admin/accounting/invariants", headers=headers)
    assert dirty.json()["clean"] is False
    assert dirty.json()["findings"][0]["check"] == "share_supply"
    with Session(world.engine) as session:
        assert session.exec(select(ReconciliationAlert)).all() == []

    raised = world.get(
        "/v1/admin/accounting/invariants?raise_alerts=true", headers=headers
    )
    assert raised.json()["clean"] is False
    with Session(world.engine) as session:
        assert len(session.exec(select(ReconciliationAlert)).all()) >= 1


def test_admin_endpoint_requires_admin(world):
    """A wallet session (not an admin credential) is denied with the
    generic, non-revealing admin-auth failure -- Phase 6 WS2 Task 3 retired
    the ambiguous `Principal(is_admin=True)` path in favor of the explicit
    `require_admin_principal` dependency, which never distinguishes
    "authenticated but not admin" from "not authenticated at all"."""
    from app.tests.test_phase4_deposits import auth

    denied = world.get("/v1/admin/accounting/invariants", headers=auth())
    assert denied.status_code == 401
