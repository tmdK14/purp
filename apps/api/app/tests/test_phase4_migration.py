"""Phase 4 schema: paper balances, NAV snapshot components, fee settlement.

Migrations run in a subprocess with ``PURP_DATABASE_URL`` because ``env.py``
resolves the URL from settings, not from ``alembic.ini`` -- the same convention
as ``test_phase3_migration.py``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, insert as sa_insert, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel

from app import models as _app_models  # noqa: F401 - registers strategy_agents for FK resolution
from app.v1.models import (
    FeeAccrual,
    NavSnapshot,
    ReconciliationAlert,
)


API_ROOT = Path(__file__).resolve().parents[2]

# The frozen paper-balance investor estate (paper_balances / paper_balance_entries)
# was relocated out of the active app metadata to ``alembic/_legacy_models.py``
# when the paper-balance investor runtime was removed. The tables still exist in
# the migrated schema; import their migration-only definitions here (registering
# them on ``SQLModel.metadata``) so these schema/constraint tests can reference
# ``PaperBalance`` / ``PaperBalanceEntry`` and compare metadata against the DB.
sys.path.insert(0, str(API_ROOT / "alembic"))
from _legacy_models import PaperBalance, PaperBalanceEntry  # noqa: E402
PHASE3_REVISION = "a1c4f7e93b20"
PHASE4_REVISION = "b7e2a9c45d10"


def alembic(
    database: Path,
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


def postgres_ddl(*args: str) -> str:
    """Render this revision's DDL for PostgreSQL without connecting to one."""
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = "postgresql+psycopg://purp:purp@localhost:5432/purp"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args, "--sql"],
        cwd=API_ROOT, env=env, text=True, capture_output=True, check=True,
    )
    return result.stdout


def table_names(database: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def columns(database: Path, table: str) -> set[str]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return {column["name"] for column in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def index_names(database: Path, table: str) -> set[str]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return {index["name"] for index in inspect(engine).get_indexes(table)}
    finally:
        engine.dispose()


def session_for(database: Path) -> Session:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    return Session(engine)


_MIGRATED_NOW = datetime(2026, 7, 24, tzinfo=timezone.utc)


def _core_insert(session: Session, model, **values):
    """Insert a row with Core so the archival flush guard is bypassed.

    :class:`PaperBalance` / :class:`PaperBalanceEntry` are archived, so an ORM
    add would be refused by the process-wide ``before_flush`` guard (with
    ``ArchivedRecordError``) whenever another test in the run has registered it,
    masking the *database* constraint these tests exist to prove. A Core
    ``insert()`` on the connection is the sanctioned seam: it never reaches the
    flush guard but still exercises the migrated schema's real CHECK/UNIQUE
    constraints, which is exactly what is under test.
    """
    session.connection().execute(sa_insert(model.__table__).values(**values))


@pytest.fixture()
def migrated(tmp_path) -> Path:
    database = tmp_path / "phase4.db"
    alembic(database, "upgrade", "head")
    return database


def test_phase4_tables_exist(migrated):
    names = table_names(migrated)
    assert "paper_balances" in names
    assert "paper_balance_entries" in names
    assert "reconciliation_alerts" in names


def test_nav_snapshot_columns_exist(migrated):
    assert {
        "trigger", "period_key", "status", "calculation_version",
        "receivables", "liabilities", "accrued_trading_fees",
        "accrued_funding", "accrued_performance_fees", "gross_exposure",
        "reconciliation",
    } <= columns(migrated, "nav_snapshots")


def test_fee_accrual_columns_exist(migrated):
    assert {
        "period_key", "total_shares", "new_high_water_mark",
        "reversal_of_id", "settlement_transaction_id",
    } <= columns(migrated, "fee_accruals")


def test_paper_balance_rejects_negative(migrated):
    with session_for(migrated) as session:
        with pytest.raises(IntegrityError, match="ck_paper_balance_nonnegative"):
            _core_insert(
                session, PaperBalance, user_id=1, balance=Decimal("-1"),
                created_at=_MIGRATED_NOW, updated_at=_MIGRATED_NOW,
            )
            session.commit()


def test_paper_balance_is_unique_per_user(migrated):
    with session_for(migrated) as session:
        _core_insert(
            session, PaperBalance, user_id=1, balance=Decimal("1"),
            created_at=_MIGRATED_NOW, updated_at=_MIGRATED_NOW,
        )
        with pytest.raises(IntegrityError, match="user_id|uq_paper_balance_user"):
            _core_insert(
                session, PaperBalance, user_id=1, balance=Decimal("2"),
                created_at=_MIGRATED_NOW, updated_at=_MIGRATED_NOW,
            )
            session.commit()


def test_paper_balance_entry_rejects_an_unknown_type(migrated):
    with session_for(migrated) as session:
        with pytest.raises(IntegrityError, match="ck_paper_balance_entry_type"):
            _core_insert(
                session, PaperBalanceEntry, user_id=1, entry_type="teleport",
                amount=Decimal("1"), balance_after=Decimal("1"),
                idempotency_key="k", created_at=_MIGRATED_NOW,
            )
            session.commit()


def test_paper_balance_entry_idempotency_is_unique(migrated):
    with session_for(migrated) as session:
        _core_insert(
            session, PaperBalanceEntry, user_id=1, entry_type="admin_grant",
            amount=Decimal("5"), balance_after=Decimal("5"),
            idempotency_key="grant-1", created_at=_MIGRATED_NOW,
        )
        with pytest.raises(
            IntegrityError, match="idempotency_key|uq_paper_balance_entry_idempotency"
        ):
            _core_insert(
                session, PaperBalanceEntry, user_id=1, entry_type="admin_grant",
                amount=Decimal("5"), balance_after=Decimal("5"),
                idempotency_key="grant-1", created_at=_MIGRATED_NOW,
            )
            session.commit()


def test_nav_snapshot_status_rejects_an_unknown_state(migrated):
    with session_for(migrated) as session:
        session.add(NavSnapshot(vault_id=1, trigger="manual", status="guessing"))
        with pytest.raises(IntegrityError, match="ck_nav_snapshot_status"):
            session.commit()


def test_nav_snapshot_period_key_is_unique_per_vault_and_trigger(migrated):
    with session_for(migrated) as session:
        for _ in range(2):
            session.add(
                NavSnapshot(
                    vault_id=1, trigger="day_boundary", period_key="day:2026-07-24",
                )
            )
        with pytest.raises(
            IntegrityError, match="period_key|uq_nav_snapshot_period"
        ):
            session.commit()


def test_nav_snapshots_without_a_period_key_may_repeat(migrated):
    """The partial unique index must not collapse ordinary trigger snapshots."""
    with session_for(migrated) as session:
        session.add(NavSnapshot(vault_id=1, trigger="fill"))
        session.add(NavSnapshot(vault_id=1, trigger="fill"))
        session.commit()


def test_fee_accrual_period_key_is_unique_per_vault(migrated):
    with session_for(migrated) as session:
        for _ in range(2):
            session.add(
                FeeAccrual(
                    vault_id=1, agent_id=1, period_key="fee:3",
                    period_start=_legacy_dt(), period_end=_legacy_dt(),
                )
            )
        with pytest.raises(IntegrityError, match="period_key|uq_fee_accrual_period"):
            session.commit()


def test_fee_accrual_status_accepts_reversal(migrated):
    with session_for(migrated) as session:
        row = FeeAccrual(
            vault_id=1, agent_id=1, period_key="fee:4-reversal",
            period_start=_legacy_dt(), period_end=_legacy_dt(), status="reversal",
        )
        session.add(row)
        session.commit()
        assert row.id is not None


def test_reconciliation_alert_row_shape(migrated):
    with session_for(migrated) as session:
        alert = ReconciliationAlert(
            vault_id=None, check_name="share_supply", message="mismatch",
            details={"expected": "1", "actual": "2"},
        )
        session.add(alert)
        session.commit()
        assert alert.severity == "critical"
        assert alert.resolved_at is None


def _legacy_dt():
    from datetime import datetime, timezone

    return datetime(2026, 7, 24, tzinfo=timezone.utc)


def test_boolean_and_numeric_defaults_render_for_postgresql():
    ddl = postgres_ddl("upgrade", f"{PHASE3_REVISION}:{PHASE4_REVISION}")
    assert "BOOLEAN DEFAULT 0" not in ddl


def test_migration_round_trips(tmp_path):
    database = tmp_path / "roundtrip.db"
    alembic(database, "upgrade", "head")
    alembic(database, "downgrade", PHASE3_REVISION)
    remaining = table_names(database)
    assert "paper_balances" not in remaining
    assert "paper_balance_entries" not in remaining
    assert "reconciliation_alerts" not in remaining
    assert "trigger" not in columns(database, "nav_snapshots")
    assert "period_key" not in columns(database, "fee_accruals")
    alembic(database, "upgrade", "head")
    assert "trigger" in columns(database, "nav_snapshots")


def test_metadata_matches_migrated_schema(migrated):
    """SQLModel metadata and the Alembic-built schema must not drift."""
    for table in (
        "paper_balances", "paper_balance_entries", "reconciliation_alerts",
        "nav_snapshots", "fee_accruals",
    ):
        declared = {column.name for column in SQLModel.metadata.tables[table].columns}
        actual = columns(migrated, table)
        assert declared == actual, (table, declared ^ actual)
