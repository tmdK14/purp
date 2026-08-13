"""privy_identities schema (Task 2): additive table binding one Privy DID to one
primary EVM wallet.

Migrations run in a subprocess with ``PURP_DATABASE_URL`` because ``env.py``
resolves the URL from settings, not from ``alembic.ini`` -- the same convention
as ``test_ws2_migration.py`` / ``test_phase4_migration.py``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel

from app import models as _models  # noqa: F401 - registers full metadata
from app.database import repository_alembic_head, repository_alembic_heads

API_ROOT = Path(__file__).resolve().parents[2]
PRE_REVISION = "ws2admin0001"
PRIVY_REVISION = "privy0001"
EXPECTED_COLUMNS = {
    "privy_user_id",
    "primary_wallet_address",
    "created_at",
    "updated_at",
    "last_verified_at",
}


def alembic(database: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT, env=env, text=True, capture_output=True, check=check,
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
        return {c["name"] for c in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def column_nullable(database: Path, table: str, column: str) -> bool:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        for c in inspect(engine).get_columns(table):
            if c["name"] == column:
                return bool(c["nullable"])
        raise AssertionError(f"{table}.{column} not found")
    finally:
        engine.dispose()


def pk_columns(database: Path, table: str) -> list[str]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return list(inspect(engine).get_pk_constraint(table)["constrained_columns"])
    finally:
        engine.dispose()


def _insert(database: Path, did: str, wallet: str) -> None:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO privy_identities "
                    "(privy_user_id, primary_wallet_address, created_at, updated_at, last_verified_at) "
                    "VALUES (:d, :w, :t, :t, :t)"
                ),
                {"d": did, "w": wallet, "t": "2026-07-29 00:00:00"},
            )
    finally:
        engine.dispose()


@pytest.fixture()
def migrated(tmp_path) -> Path:
    database = tmp_path / "privy.db"
    alembic(database, "upgrade", "head")
    return database


# --- structure -------------------------------------------------------------

def test_upgrade_creates_table_with_exact_five_columns(migrated):
    assert "privy_identities" in table_names(migrated)
    assert columns(migrated, "privy_identities") == EXPECTED_COLUMNS


def test_primary_key_is_privy_user_id(migrated):
    assert pk_columns(migrated, "privy_identities") == ["privy_user_id"]


def test_primary_wallet_address_is_not_null(migrated):
    assert column_nullable(migrated, "privy_identities", "primary_wallet_address") is False


def test_primary_wallet_address_has_unique_constraint(migrated):
    engine = create_engine(f"sqlite:///{migrated.as_posix()}")
    try:
        insp = inspect(engine)
        unique_cols = [
            uc["column_names"] for uc in insp.get_unique_constraints("privy_identities")
        ]
        unique_idx = [
            ix["column_names"] for ix in insp.get_indexes("privy_identities") if ix["unique"]
        ]
        assert ["primary_wallet_address"] in unique_cols + unique_idx
    finally:
        engine.dispose()


# --- constraint behavior ---------------------------------------------------

def test_duplicate_did_rejected(migrated):
    _insert(migrated, "did:privy:one", "0x" + "a" * 40)
    with pytest.raises(IntegrityError):
        _insert(migrated, "did:privy:one", "0x" + "b" * 40)  # same PK


def test_duplicate_wallet_rejected(migrated):
    _insert(migrated, "did:privy:one", "0x" + "a" * 40)
    with pytest.raises(IntegrityError):
        _insert(migrated, "did:privy:two", "0x" + "a" * 40)  # same wallet


# --- additive / reversible -------------------------------------------------

def test_existing_tables_remain_intact_after_upgrade(migrated):
    names = table_names(migrated)
    for preexisting in ("user_sessions", "auth_nonces", "audit_events"):
        assert preexisting in names


def test_downgrade_drops_only_privy_identities(tmp_path):
    database = tmp_path / "privy-down.db"
    # Upgrade to the privy revision ITSELF (not the reconciled merge head): the
    # Plan 7 live-chain branches separately from PRE_REVISION, so this isolates
    # exactly the privy0001 migration's effect for the drop-only assertion.
    alembic(database, "upgrade", PRIVY_REVISION)
    before = table_names(database)
    assert "privy_identities" in before

    alembic(database, "downgrade", PRE_REVISION)
    after = table_names(database)
    assert "privy_identities" not in after
    # only privy_identities was removed; everything else is intact
    assert before - after == {"privy_identities"}
    assert "user_sessions" in after and "auth_nonces" in after


def test_fresh_sqlite_upgrade_then_downgrade_succeeds(tmp_path):
    database = tmp_path / "privy-cycle.db"
    # subprocess helper uses check=True, so a non-zero exit fails the test
    alembic(database, "upgrade", "head")
    alembic(database, "downgrade", PRE_REVISION)
    assert "privy_identities" not in table_names(database)
    alembic(database, "upgrade", "head")  # re-upgrade also clean
    assert "privy_identities" in table_names(database)


# --- model / metadata / head ----------------------------------------------

def test_model_metadata_matches_migration(migrated):
    declared = {c.name for c in SQLModel.metadata.tables["privy_identities"].columns}
    assert declared == columns(migrated, "privy_identities")


def test_single_alembic_head_after_plan7_reconciliation():
    # After reconciling main's Privy lineage with Plan 7, privy0001 and
    # live18allocprefs01 are unified by a no-op merge revision. Exactly one head
    # must remain, and it must be that merge point (privy0001 is now an ancestor,
    # never itself the head).
    heads = repository_alembic_heads()
    assert len(heads) == 1, f"expected a single head, got {sorted(heads)}"
    assert PRIVY_REVISION not in heads
    assert "live18allocprefs01" not in heads
    # The merge point must remain in the lineage, but it is no longer the tip:
    # every later migration moves the head, so pinning the tip here would break
    # on each one. Assert the property the reconciliation actually guarantees --
    # a single head, with the merge revision still an ancestor of it.
    from alembic.script import ScriptDirectory
    from app.database import _alembic_config

    scripts = ScriptDirectory.from_config(_alembic_config())
    lineage = {s.revision for s in scripts.iterate_revisions(repository_alembic_head(), "base")}
    assert "961b48883a3a" in lineage


# --- postgres DDL (offline, no server) -------------------------------------

def test_postgresql_ddl_has_unique_inside_create_and_format_check():
    ddl = postgres_ddl("upgrade", f"{PRE_REVISION}:{PRIVY_REVISION}")
    assert "CREATE TABLE privy_identities" in ddl
    assert "UNIQUE (primary_wallet_address)" in ddl  # uniqueness in the CREATE TABLE
    # PostgreSQL-only lowercase EVM format check
    assert "primary_wallet_address ~ '^0x[0-9a-f]{40}$'" in ddl
