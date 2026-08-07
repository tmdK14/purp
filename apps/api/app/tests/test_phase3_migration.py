"""Phase 3 schema: new tables, columns, and constraint widening.

Migrations run in a subprocess with ``PURP_DATABASE_URL`` because ``env.py``
resolves the URL from settings, not from ``alembic.ini`` -- the same convention
as ``test_v1_migration.py``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents for FK resolution
from app.v1.models import Order, PositionFundingAccrual, VaultRiskState


API_ROOT = Path(__file__).resolve().parents[2]
PHASE2_REVISION = "74ac0c85427e"
PHASE3_REVISION = "a1c4f7e93b20"
PURGE_FLAG = "PURP_PHASE3_PURGE_LEGACY_INTENTS"


def alembic(
    database: Path,
    *args: str,
    extra_env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = f"sqlite:///{database.as_posix()}"
    env.pop(PURGE_FLAG, None)
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


def postgres_ddl(*args: str) -> str:
    """Render this revision's DDL for PostgreSQL without connecting to one.

    Alembic's offline mode compiles against the URL's dialect, which is the
    only way to catch a default that SQLite tolerates and PostgreSQL rejects.
    """
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = "postgresql+psycopg://purp:purp@localhost:5432/purp"
    env.pop(PURGE_FLAG, None)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args, "--sql"],
        cwd=API_ROOT, env=env, text=True, capture_output=True, check=True,
    )
    return result.stdout


_FILLERS = {
    "INTEGER": "0",
    "VARCHAR": "''",
    "NUMERIC": "0",
    "BOOLEAN": "0",
    "DATETIME": "'2026-07-23 00:00:00'",
    "JSON": "'{}'",
    "FLOAT": "0",
    "TEXT": "''",
}


def insert_row(database: Path, table: str, **overrides: object) -> None:
    """Insert one row, filling every required column with a neutral value.

    Seeding rows by reflection keeps these tests from having to restate a
    Phase 2 table definition that later revisions will keep changing.
    """
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        values: dict[str, str] = {}
        for column in inspect(engine).get_columns(table):
            name = column["name"]
            if name in overrides:
                literal = str(overrides[name]).replace("'", "''")
                values[name] = f"'{literal}'"
                continue
            if name == "id":
                continue
            if column["nullable"] or column.get("default") is not None:
                continue
            kind = str(column["type"]).split("(")[0].upper()
            values[name] = _FILLERS[kind]
        statement = (
            f"INSERT INTO {table} ({', '.join(values)}) "
            f"VALUES ({', '.join(values.values())})"
        )
        with engine.begin() as connection:
            connection.execute(text(statement))
    finally:
        engine.dispose()


def scalar(database: Path, statement: str) -> object:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        with engine.begin() as connection:
            return connection.execute(text(statement)).scalar_one()
    finally:
        engine.dispose()


def table_names(database: Path) -> set[str]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


@pytest.fixture()
def migrated(tmp_path) -> Path:
    database = tmp_path / "phase3.db"
    alembic(database, "upgrade", "head")
    return database


def columns(database: Path, table: str) -> set[str]:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    try:
        return {column["name"] for column in inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def session_for(database: Path) -> Session:
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    return Session(engine)


def test_phase3_tables_exist(migrated):
    engine = create_engine(f"sqlite:///{migrated.as_posix()}")
    names = set(inspect(engine).get_table_names())
    engine.dispose()
    assert "vault_risk_state" in names
    assert "position_funding_accruals" in names


def test_phase3_columns_exist(migrated):
    assert {
        "action", "time_in_force", "reduce_only", "client_order_id",
        "filled_quantity", "remaining_quantity", "fees_paid", "expires_at",
        "rejection_code", "sequence", "execution_mode",
    } <= columns(migrated, "orders")
    assert "cash_balance" in columns(migrated, "vaults")
    assert "action" in columns(migrated, "trade_intents")
    assert {"is_maker", "sequence"} <= columns(migrated, "fills")
    assert {
        "fees_paid", "funding_paid", "average_exit_price", "exited_quantity",
        "total_bought", "total_sold",
    } <= columns(migrated, "positions")
    assert {
        "rejected_rule", "limit_value", "requested_value", "evaluation_ms",
    } <= columns(migrated, "risk_decisions")


def test_order_status_accepts_expired(migrated):
    """The Phase 2 CHECK constraint omitted 'expired'; Phase 3 needs it."""
    with session_for(migrated) as session:
        order = Order(
            trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
            side="long", order_type="limit", status="expired",
        )
        session.add(order)
        session.commit()
        assert order.id is not None


def test_order_execution_mode_rejects_a_real_mode(migrated):
    """``execution_mode`` is the sole database-level "no real order" guarantee."""
    with session_for(migrated) as session:
        session.add(
            Order(
                trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
                side="long", order_type="market", execution_mode="live",
            )
        )
        with pytest.raises(IntegrityError, match="ck_order_execution_mode_simulated"):
            session.commit()


def test_a_shadow_order_may_name_the_real_venue_it_shadows(migrated):
    """``venue`` says which book priced the order; it is deliberately open."""
    with session_for(migrated) as session:
        order = Order(
            trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
            side="long", order_type="market",
            execution_mode="restricted_live", venue="binance",
        )
        session.add(order)
        session.commit()
        assert order.id is not None


def test_a_restricted_live_order_needs_no_venue(migrated):
    # After the v1_vault_live_mode contract, the only accepted execution mode is
    # restricted_live and the shadow-names-its-venue rule is gone: an order needs
    # no venue string to be valid.
    with session_for(migrated) as session:
        order = Order(
            trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
            side="long", order_type="market",
        )
        session.add(order)
        session.commit()
        assert order.execution_mode == "restricted_live"
        assert order.venue == ""


def test_an_active_paper_order_is_rejected_by_the_live_contract(migrated):
    with session_for(migrated) as session:
        session.add(
            Order(
                trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
                side="long", order_type="market", execution_mode="paper",
            )
        )
        with pytest.raises(IntegrityError, match="ck_order_execution_mode_simulated"):
            session.commit()


# --- constraint coverage --------------------------------------------------


def test_order_side_rejects_the_phase2_vocabulary(migrated):
    with session_for(migrated) as session:
        session.add(
            Order(
                trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
                side="buy", order_type="market",
            )
        )
        with pytest.raises(IntegrityError, match="ck_order_side"):
            session.commit()


def test_order_action_rejects_an_unknown_action(migrated):
    with session_for(migrated) as session:
        session.add(
            Order(
                trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
                side="long", order_type="market", action="frobnicate",
            )
        )
        with pytest.raises(IntegrityError, match="ck_order_action"):
            session.commit()


def test_order_time_in_force_rejects_an_unknown_value(migrated):
    with session_for(migrated) as session:
        session.add(
            Order(
                trade_intent_id=1, vault_id=1, agent_id=1, market="BTC-PERP",
                side="long", order_type="market", time_in_force="whenever",
            )
        )
        with pytest.raises(IntegrityError, match="ck_order_time_in_force"):
            session.commit()


def test_position_side_rejects_the_phase2_vocabulary(migrated):
    with pytest.raises(IntegrityError, match="ck_position_side"):
        insert_row(migrated, "positions", side="buy", status="open", market="BTC-PERP")


def test_close_only_without_a_reason_is_rejected(migrated):
    with session_for(migrated) as session:
        session.add(VaultRiskState(vault_id=1, close_only=True, close_only_reason=""))
        with pytest.raises(IntegrityError, match="ck_vault_risk_state_close_only_coherent"):
            session.commit()


def test_a_reason_without_close_only_is_rejected(migrated):
    with session_for(migrated) as session:
        session.add(
            VaultRiskState(vault_id=1, close_only=False, close_only_reason="paused")
        )
        with pytest.raises(IntegrityError, match="ck_vault_risk_state_close_only_coherent"):
            session.commit()


# --- the headline vocabulary constraints ---------------------------------


def test_trade_intent_side_rejects_the_phase2_vocabulary(migrated):
    with pytest.raises(IntegrityError, match="ck_trade_intent_side"):
        insert_row(migrated, "trade_intents", side="buy", action="open", status="received")


def test_trade_intent_action_rejects_an_unknown_action(migrated):
    with pytest.raises(IntegrityError, match="ck_trade_intent_action"):
        insert_row(
            migrated, "trade_intents", side="long", action="frobnicate", status="received"
        )


# --- PostgreSQL-compatible defaults --------------------------------------


def test_boolean_defaults_are_rendered_as_booleans_for_postgresql():
    """``BOOLEAN DEFAULT 0`` is rejected by PostgreSQL 16."""
    ddl = postgres_ddl("upgrade", f"{PHASE2_REVISION}:{PHASE3_REVISION}")
    assert "BOOLEAN DEFAULT 0" not in ddl
    assert "BOOLEAN DEFAULT false" in ddl


# --- upgrading a database that still holds Phase 2 rows ------------------


def legacy_database(tmp_path, name: str, table: str) -> Path:
    database = tmp_path / name
    alembic(database, "upgrade", PHASE2_REVISION)
    status = "received" if table == "trade_intents" else "open"
    insert_row(database, table, side="buy", status=status)
    return database


def test_upgrade_refuses_to_run_over_legacy_trade_intent_sides(tmp_path):
    database = legacy_database(tmp_path, "legacy_intents.db", "trade_intents")
    result = alembic(database, "upgrade", "head", check=False)
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "trade_intents" in output
    assert PURGE_FLAG + "=1" in output
    assert "1 row" in output
    # The message must name every table the purge touches, or an operator
    # cannot tell what opting in will actually cost them.
    for referencing in ("orders", "fills", "risk_decisions", "v1_agent_decisions"):
        assert referencing in output
    # The default path must change nothing at all.
    assert "action" not in columns(database, "trade_intents")
    assert scalar(database, "SELECT COUNT(*) FROM trade_intents") == 1


def test_opting_in_purges_legacy_trade_intents(tmp_path):
    database = legacy_database(tmp_path, "purge_intents.db", "trade_intents")
    alembic(database, "upgrade", "head", extra_env={PURGE_FLAG: "1"})
    assert "action" in columns(database, "trade_intents")
    assert scalar(database, "SELECT COUNT(*) FROM trade_intents") == 0


def test_opting_in_does_not_orphan_agent_decisions(tmp_path):
    """``v1_agent_decisions.trade_intent_id`` is a real FK to the purged table.

    SQLite does not enforce foreign keys by default, so a purge that ignores
    this column reports success while leaving a dangling reference; the same
    DELETE raises ``ForeignKeyViolation`` on PostgreSQL 16 and aborts the
    entire opt-in escape hatch. The column is nullable, so nulling it is
    lossless and keeps the decision record itself.
    """
    database = legacy_database(tmp_path, "purge_decisions.db", "trade_intents")
    intent_id = scalar(database, "SELECT id FROM trade_intents")
    insert_row(database, "v1_agent_decisions", trade_intent_id=intent_id)

    alembic(database, "upgrade", "head", extra_env={PURGE_FLAG: "1"})

    assert scalar(database, "SELECT COUNT(*) FROM trade_intents") == 0
    assert scalar(database, "SELECT COUNT(*) FROM v1_agent_decisions") == 1
    dangling = scalar(
        database,
        "SELECT COUNT(*) FROM v1_agent_decisions d WHERE d.trade_intent_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM trade_intents t WHERE t.id = d.trade_intent_id)",
    )
    assert dangling == 0


def test_upgrade_refuses_to_run_over_legacy_position_sides(tmp_path):
    database = legacy_database(tmp_path, "legacy_positions.db", "positions")
    result = alembic(database, "upgrade", "head", check=False)
    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "positions" in output
    assert PURGE_FLAG + "=1" in output


def test_opting_in_purges_legacy_positions(tmp_path):
    database = legacy_database(tmp_path, "purge_positions.db", "positions")
    alembic(database, "upgrade", "head", extra_env={PURGE_FLAG: "1"})
    assert scalar(database, "SELECT COUNT(*) FROM positions") == 0


# --- a downgrade that still runs when it is needed ------------------------


def test_downgrade_maps_the_widened_status_back_to_cancelled(tmp_path):
    database = tmp_path / "expired.db"
    alembic(database, "upgrade", "head")
    insert_row(database, "trade_intents", side="long", action="open", status="expired")
    insert_row(
        database, "orders", side="long", action="open", status="expired",
        time_in_force="gtc", execution_mode="restricted_live", order_type="limit",
    )
    # Downgrading a populated database below Phase 4 crosses the exact-decimal
    # conversion, which is lossy by design and requires the explicit opt-in.
    alembic(
        database, "downgrade", PHASE2_REVISION,
        extra_env={"PURP_PHASE4_ALLOW_LOSSY_DOWNGRADE": "1"},
    )
    assert scalar(database, "SELECT status FROM trade_intents") == "cancelled"
    assert scalar(database, "SELECT status FROM orders") == "cancelled"


def test_funding_accrual_is_unique_per_position_and_period(migrated):
    with session_for(migrated) as session:
        for _ in range(2):
            session.add(
                PositionFundingAccrual(
                    position_id=1, vault_id=1, period_key="BTC-PERP:2026-07-23T00",
                    funding_rate=Decimal("0.0001"), position_notional=Decimal("100"),
                    amount=Decimal("-0.00125"),
                )
            )
        # SQLite names the columns, PostgreSQL names the constraint.
        with pytest.raises(IntegrityError, match="position_id|uq_funding_position_period"):
            session.commit()


def test_risk_state_rejects_an_unknown_close_only_reason(migrated):
    with session_for(migrated) as session:
        session.add(
            VaultRiskState(vault_id=1, close_only=True, close_only_reason="whatever")
        )
        with pytest.raises(IntegrityError, match="ck_vault_risk_state_reason"):
            session.commit()


def test_migration_round_trips(tmp_path):
    database = tmp_path / "roundtrip.db"
    alembic(database, "upgrade", "head")
    alembic(database, "downgrade", PHASE2_REVISION)
    # Compare table names against table names: the previous spelling compared a
    # table name to the *columns of orders*, so it could never fail.
    remaining = table_names(database)
    assert "vault_risk_state" not in remaining
    assert "position_funding_accruals" not in remaining
    assert "action" not in columns(database, "orders")
    alembic(database, "upgrade", "head")
    assert "action" in columns(database, "orders")


def test_metadata_matches_migrated_schema(migrated):
    """SQLModel metadata and the Alembic-built schema must not drift."""
    for table in (
        "vault_risk_state", "position_funding_accruals",
        "orders", "positions", "fills", "risk_decisions", "trade_intents",
    ):
        declared = {column.name for column in SQLModel.metadata.tables[table].columns}
        actual = columns(migrated, table)
        assert declared == actual, (table, declared ^ actual)
