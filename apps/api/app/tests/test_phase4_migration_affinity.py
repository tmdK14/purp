"""Migrated SQLite schemas must actually store exact decimals (repair I-1).

The ORM's ``PreciseNumeric`` gives money columns TEXT affinity on SQLite; the
Alembic-built schema must agree, and ``alembic check`` must be clean on every
supported upgrade path — not by suppressing type comparison, but because the
migrated schema really has the intended affinity.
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
from sqlmodel import Session, SQLModel

from app import models as _app_models  # noqa: F401 - registers strategy_agents
from app.v1.models import PreciseNumeric, Vault


API_ROOT = Path(__file__).resolve().parents[2]

# ``paper_balances`` was relocated out of the active app metadata to
# ``alembic/_legacy_models.py`` when the paper-balance investor runtime was
# removed; the table still exists in the migrated schema. Import its
# migration-only definition here so this affinity test can reference it.
sys.path.insert(0, str(API_ROOT / "alembic"))
from _legacy_models import PaperBalance  # noqa: E402
PHASE3_REVISION = "a1c4f7e93b20"
PHASE4_REVISION = "b7e2a9c45d10"


def alembic(database: Path, *args: str, check: bool = True):
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT, env=env, text=True, capture_output=True, check=check,
    )


def column_affinity(database: Path, table: str, column: str) -> str:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        with engine.begin() as connection:
            rows = connection.execute(text(f"PRAGMA table_info({table})")).all()
        for row in rows:
            if row[1] == column:
                return str(row[2]).upper()
        raise AssertionError(f"{table}.{column} not found")
    finally:
        engine.dispose()


@pytest.fixture()
def fresh_head(tmp_path) -> Path:
    database = tmp_path / "fresh.db"
    alembic(database, "upgrade", "head")
    return database


@pytest.fixture()
def upgraded_from_phase3(tmp_path) -> Path:
    database = tmp_path / "phase3.db"
    alembic(database, "upgrade", PHASE3_REVISION)
    # Populate a Phase 3 money value so the conversion demonstrably preserves
    # existing data rather than merely surviving an empty database.
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO vaults (agent_id, name, base_asset, mode, status,"
                " capacity, minimum_deposit, maximum_deposit_per_user,"
                " total_shares, gross_asset_value, net_asset_value, cash_balance,"
                " share_price, high_water_mark, performance_fee_bps,"
                " protocol_fee_share_bps, deposits_enabled, withdrawals_enabled,"
                " created_at, updated_at)"
                " VALUES (1, 'legacy', 'USDC', 'paper', 'active', 0, 0, 0,"
                " 0, 0, 0, 123.25, 1, 1, 0, 0, 0, 0,"
                " '2026-07-23 00:00:00', '2026-07-23 00:00:00')"
            )
        )
    engine.dispose()
    alembic(database, "upgrade", "head")
    return database


# --- alembic check is clean on both supported paths -------------------------


def test_alembic_check_is_clean_on_a_fresh_database(fresh_head):
    result = alembic(fresh_head, "check", check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_alembic_check_is_clean_after_upgrading_from_phase3(upgraded_from_phase3):
    result = alembic(upgraded_from_phase3, "check", check=False)
    assert result.returncode == 0, result.stdout + result.stderr


# --- the migrated schema really has TEXT affinity ---------------------------


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("paper_balances", "balance"),          # Phase 4 table
        ("nav_snapshots", "receivables"),       # Phase 4 added column
        ("vaults", "cash_balance"),             # pre-existing Phase 1-3 column
        ("positions", "realized_pnl"),          # Phase 3 column
        ("fills", "price"),                     # Phase 3 column
    ],
)
def test_migrated_money_columns_have_text_affinity(fresh_head, table, column):
    affinity = column_affinity(fresh_head, table, column)
    assert "VARCHAR" in affinity or "TEXT" in affinity, (table, column, affinity)


def test_existing_values_survive_the_conversion(upgraded_from_phase3):
    engine = create_engine(f"sqlite:///{upgraded_from_phase3.as_posix()}")
    with engine.begin() as connection:
        stored = connection.execute(
            text("SELECT cash_balance, typeof(cash_balance) FROM vaults")
        ).one()
    engine.dispose()
    assert Decimal(str(stored[0])) == Decimal("123.25")
    assert "VARCHAR" in column_affinity(upgraded_from_phase3, "vaults", "cash_balance") or (
        "TEXT" in column_affinity(upgraded_from_phase3, "vaults", "cash_balance")
    )


# --- exact round-trips through the MIGRATED schema (not create_all) --------


def orm_session(database: Path) -> Session:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    return Session(engine)


@pytest.mark.parametrize(
    "value",
    [
        Decimal("123.456789012345678901"),   # beyond IEEE-754 double precision
        Decimal("0.000000000000000001"),     # smallest 18-dp quantum
        Decimal("-9876543210.123456789012345678"),  # negative, wide
        Decimal("10000.100000000000000001"), # 18 dp with a trailing 1
    ],
)
def test_exact_round_trip_through_the_migrated_schema(fresh_head, value):
    from app.v1.money import q

    now = datetime(2026, 7, 24, tzinfo=timezone.utc)
    with orm_session(fresh_head) as session:
        # PaperBalance is archived: seed it with a Core insert so the
        # process-wide flush guard (registered when any sibling test imports it)
        # cannot mask this test's decimal-fidelity check with a refusal.
        session.connection().execute(
            sa_insert(PaperBalance.__table__).values(
                user_id=1, balance=q(abs(value)), created_at=now, updated_at=now
            )
        )
        vault = Vault(agent_id=1, name="rt", mode="restricted_live", status="active",
                      cash_balance=q(value))
        session.add(vault)
        session.commit()
        session.expire_all()
        assert q(session.get(Vault, vault.id).cash_balance) == q(value)


# --- PostgreSQL rendering unchanged -----------------------------------------


def test_postgresql_ddl_still_renders_numeric_38_18():
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = "postgresql+psycopg://purp:purp@localhost:5432/purp"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade",
         f"{PHASE3_REVISION}:head", "--sql"],
        cwd=API_ROOT, env=env, text=True, capture_output=True, check=True,
    )
    ddl = result.stdout
    assert "NUMERIC(38, 18)" in ddl
    # The SQLite-only conversion must be a no-op for PostgreSQL: no money
    # column may be retyped, so no ALTER ... TYPE VARCHAR may appear at all.
    # (Ordinary VARCHAR *string* columns in CREATE TABLE are expected.)
    import re

    assert not re.search(r"ALTER\s+COLUMN\s+\S+\s+TYPE\s+VARCHAR", ddl, re.I), ddl


# --- constraints survive the batch recreation -------------------------------


def test_constraints_survive_conversion(fresh_head):
    import sqlalchemy.exc

    engine = create_engine(f"sqlite:///{fresh_head.as_posix()}")
    with engine.connect() as connection:
        with pytest.raises(sqlalchemy.exc.IntegrityError):
            connection.execute(
                text(
                    "INSERT INTO paper_balances (user_id, balance, created_at, updated_at)"
                    " VALUES (1, '-1.000000000000000000',"
                    " '2026-07-24 00:00:00', '2026-07-24 00:00:00')"
                )
            )
    indexes = {
        index["name"]
        for index in inspect(engine).get_indexes("paper_balance_entries")
    }
    engine.dispose()
    assert "uq_paper_balance_entry_idempotency" in indexes


def test_orm_metadata_and_migrated_schema_agree_on_types(fresh_head):
    """Compare affinities, not just names, for every PreciseNumeric column."""
    engine = create_engine(f"sqlite:///{fresh_head.as_posix()}")
    inspector = inspect(engine)
    mismatches = []
    for table_name, table in SQLModel.metadata.tables.items():
        precise = {c.name for c in table.columns if isinstance(c.type, PreciseNumeric)}
        if not precise:
            continue
        for column in inspector.get_columns(table_name):
            if column["name"] in precise:
                rendered = str(column["type"]).upper()
                if "VARCHAR" not in rendered and "TEXT" not in rendered:
                    mismatches.append(f"{table_name}.{column['name']}: {rendered}")
    engine.dispose()
    assert mismatches == []


# --- forward-fix downgrade policy -------------------------------------------


def test_downgrade_with_populated_money_data_is_refused(upgraded_from_phase3):
    result = alembic(upgraded_from_phase3, "downgrade", PHASE4_REVISION, check=False)
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "forward-fix" in output.lower()
    # The refusal names the explicit opt-in, mirroring the Phase 3 purge flag.
    assert "PURP_PHASE4_ALLOW_LOSSY_DOWNGRADE" in output


def test_downgrade_of_an_empty_database_still_round_trips(tmp_path):
    database = tmp_path / "empty-roundtrip.db"
    alembic(database, "upgrade", "head")
    alembic(database, "downgrade", PHASE3_REVISION)
    alembic(database, "upgrade", "head")
    result = alembic(database, "check", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
