"""Phase 6 WS2 (Admin Controls) schema: admin sessions, login requests, and
control-state provenance columns on markets / strategy_agents / vault_risk_state.

Migrations run in a subprocess with ``PURP_DATABASE_URL`` because ``env.py``
resolves the URL from settings, not from ``alembic.ini`` -- the same convention
as ``test_phase4_migration.py`` and ``test_v2_migration.py``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlmodel import SQLModel

from app import models as _legacy_models  # noqa: F401 - registers full metadata


API_ROOT = Path(__file__).resolve().parents[2]
PRE_WS2_REVISION = "2f6c8a1d9e40"
WS2_REVISION = "ws2admin0001"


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


def indexes(database: Path, table: str) -> list[dict]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return inspect(engine).get_indexes(table)
    finally:
        engine.dispose()


def column_nullable(database: Path, table: str, column: str) -> bool:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        for col in inspect(engine).get_columns(table):
            if col["name"] == column:
                return bool(col["nullable"])
        raise AssertionError(f"{table}.{column} not found")
    finally:
        engine.dispose()


@pytest.fixture()
def migrated(tmp_path) -> Path:
    database = tmp_path / "ws2.db"
    alembic(database, "upgrade", "head")
    return database


def test_fresh_upgrade_creates_ws2_objects(migrated):
    names = table_names(migrated)
    assert "admin_sessions" in names
    assert "admin_login_requests" in names

    assert "admin_disabled" in columns(migrated, "markets")
    assert not column_nullable(migrated, "markets", "admin_disabled")

    assert "performance_under_review_at" in columns(migrated, "strategy_agents")

    vault_risk_state_columns = columns(migrated, "vault_risk_state")
    assert "close_only_manual_set_at" in vault_risk_state_columns
    assert "close_only_manual_actor" in vault_risk_state_columns


def test_upgrade_from_current_head_2f6c8a1d9e40(tmp_path):
    database = tmp_path / "ws2-incremental.db"
    alembic(database, "upgrade", PRE_WS2_REVISION)
    assert "admin_sessions" not in table_names(database)
    assert "admin_disabled" not in columns(database, "markets")

    alembic(database, "upgrade", "head")
    assert "admin_sessions" in table_names(database)
    assert "admin_login_requests" in table_names(database)
    assert "admin_disabled" in columns(database, "markets")
    assert "performance_under_review_at" in columns(database, "strategy_agents")
    assert "close_only_manual_set_at" in columns(database, "vault_risk_state")
    assert "close_only_manual_actor" in columns(database, "vault_risk_state")


def test_downgrade_removes_ws2_objects(tmp_path):
    database = tmp_path / "ws2-downgrade.db"
    alembic(database, "upgrade", "head")
    alembic(database, "downgrade", PRE_WS2_REVISION)

    remaining = table_names(database)
    assert "admin_sessions" not in remaining
    assert "admin_login_requests" not in remaining
    assert "admin_disabled" not in columns(database, "markets")
    assert "performance_under_review_at" not in columns(database, "strategy_agents")
    assert "close_only_manual_set_at" not in columns(database, "vault_risk_state")
    assert "close_only_manual_actor" not in columns(database, "vault_risk_state")

    alembic(database, "upgrade", "head")
    assert "admin_sessions" in table_names(database)


def test_no_orm_alembic_drift(migrated):
    """SQLModel metadata matches the migrated schema (no missing/extra columns)."""
    for table in (
        "admin_sessions",
        "admin_login_requests",
        "markets",
        "strategy_agents",
        "vault_risk_state",
    ):
        declared = {column.name for column in SQLModel.metadata.tables[table].columns}
        actual = columns(migrated, table)
        assert declared == actual, (table, declared ^ actual)


def test_exchange_code_hash_is_unique_and_expiry_indexed(migrated):
    login_request_indexes = indexes(migrated, "admin_login_requests")
    session_indexes = indexes(migrated, "admin_sessions")

    def find(index_list, column_name, *, unique_required=None):
        for index in index_list:
            if index["column_names"] == [column_name]:
                if unique_required is None or index["unique"] == unique_required:
                    return index
        return None

    exchange_code_index = find(
        login_request_indexes, "exchange_code_hash", unique_required=True
    )
    assert exchange_code_index is not None, login_request_indexes

    login_expiry_index = find(login_request_indexes, "expires_at")
    assert login_expiry_index is not None, login_request_indexes

    token_prefix_index = find(session_indexes, "token_prefix", unique_required=True)
    assert token_prefix_index is not None, session_indexes

    session_expiry_index = find(session_indexes, "expires_at")
    assert session_expiry_index is not None, session_indexes


def test_postgresql_ddl_renders(tmp_path):
    ddl = postgres_ddl("upgrade", f"{PRE_WS2_REVISION}:{WS2_REVISION}")
    assert "CREATE TABLE admin_sessions" in ddl
    assert "CREATE TABLE admin_login_requests" in ddl
    assert "ALTER TABLE markets ADD COLUMN admin_disabled" in ddl
