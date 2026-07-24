"""Migration adoption and repair.

The failure these guard against is a deploy-time crash loop against a live
database, which is the worst place to discover a schema assumption is wrong. Each
test reproduces a real state the production database could be in and asserts what
`migrate()` does about it.

The state that matters most is the third: a database stamped at one revision that
already contains objects from a later one. That is what a `create_all` bootstrap
leaves behind, and a plain `upgrade` dies on it.
"""
from __future__ import annotations

import pytest
from alembic import command
from sqlmodel import SQLModel

from app import database


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """Point the module engine at a throwaway file database."""
    from sqlalchemy import create_engine

    url = f"sqlite:///{tmp_path / 'doctor.db'}"
    engine = create_engine(url, connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", engine)
    import app.models  # noqa: F401  — register metadata
    return engine


def _stamp(engine, revision: str) -> None:
    cfg = database._alembic_config()
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.stamp(cfg, revision)


def test_fresh_database_upgrades_to_head(db):
    database.migrate()
    state = database.diagnose_migration_state()
    assert state["current_revision"] == state["head_revision"]
    assert state["table_count"] > 40


def test_pre_alembic_database_is_adopted(db):
    """The deployed Postgres shape: baseline tables, no alembic_version."""
    database._create_baseline_tables(db)
    assert {
        "actor_type",
        "actor_id",
        "before",
        "after",
        "ip_address",
        "user_agent",
        "created_at",
    }.isdisjoint({
        column["name"]
        for column in __import__("sqlalchemy").inspect(db).get_columns("audit_events")
    })
    assert "alembic_version" not in set(
        __import__("sqlalchemy").inspect(db).get_table_names()
    )

    database.migrate()
    state = database.diagnose_migration_state()
    assert state["current_revision"] == state["head_revision"]


def test_stamped_but_already_ahead_is_repaired(db):
    """The audit's exact finding.

    `create_all` produced every table and column, but alembic_version says
    baseline. A plain upgrade fails with "table strategy_agents already exists";
    the repair stamps past what is provably present instead.
    """
    SQLModel.metadata.create_all(db)
    _stamp(db, database.BASELINE_REVISION)

    before = database.diagnose_migration_state()
    assert before["current_revision"] == database.BASELINE_REVISION
    assert any(p["fully_applied"] for p in before["pending"])

    database.migrate()

    after = database.diagnose_migration_state()
    assert after["current_revision"] == after["head_revision"]


def test_repair_understands_added_columns_not_only_tables(db):
    """A column-only revision must be detected as applied too.

    The first version of this repair looked at `create_table` alone. It stamped
    past the table revisions and then died on the first `add_column`, because
    `create_all` had created that column as well.
    """
    SQLModel.metadata.create_all(db)
    _stamp(db, database.BASELINE_REVISION)

    state = database.diagnose_migration_state()
    column_revisions = [
        p for p in state["pending"]
        if p["creates"] and all("." in obj for obj in p["creates"])
    ]
    assert column_revisions, "expected at least one column-only revision"
    assert all(p["fully_applied"] for p in column_revisions)


def test_genuinely_partial_state_refuses_rather_than_guessing(db):
    """Half a revision applied is not automatically repairable.

    Stamping past it would leave the missing objects absent forever; running it
    would fail on the ones present. Neither is safe, so it raises with the
    specifics and waits for a human.
    """
    SQLModel.metadata.create_all(
        db,
        tables=[
            t for name, t in SQLModel.metadata.tables.items()
            if name in database._BASELINE_TABLES
        ],
    )
    SQLModel.metadata.create_all(db, tables=[SQLModel.metadata.tables["strategy_agents"]])
    _stamp(db, database.BASELINE_REVISION)

    with pytest.raises(database.PartialMigrationState) as exc:
        database.migrate()

    message = str(exc.value)
    assert "strategy_agents" in message, "the report must name what it found"
    assert "missing" in message, "and what it did not find"


def test_create_all_database_stamps_past_data_only_and_later_revisions(db):
    """The exact create_all-ahead scenario a data-only revision must not block.

    ``create_all`` produces every table and column at today's shape,
    including the ones a later, table-creating revision would add -- but the
    database is stamped one revision behind a create-less, data-only
    revision (c3f1b8d67e22, the phase4 SQLite exact-decimal affinity
    conversion) that sits directly in front of it (14ba17f09785, vault
    marketplace metrics). ``migrate()`` must stamp past both and reach head
    without trying to re-create anything that already exists.
    """
    SQLModel.metadata.create_all(db)
    _stamp(db, "b7e2a9c45d10")

    database.migrate()

    state = database.diagnose_migration_state()
    assert state["current_revision"] == state["head_revision"]


def test_incrementally_migrated_database_runs_data_only_migration_once(db):
    """A database genuinely one revision behind a data-only migration -- built
    by real incremental `alembic upgrade`, not `create_all` -- must have that
    migration's `upgrade()` actually execute exactly once, not get silently
    stamped past it.

    Before the fix, a create-less revision counted as vacuously
    "fully_applied" unconditionally, so this genuinely-pending SQLite
    exact-decimal affinity conversion (c3f1b8d67e22) executed zero times on
    every ordinary startup that reached this state -- leaving `vaults`'
    decimal columns on SQLite's float-coercing NUMERIC affinity forever.
    """
    import sqlalchemy as sa

    cfg = database._alembic_config()
    with db.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "b7e2a9c45d10")

    def _share_price_type() -> str:
        columns = sa.inspect(db).get_columns("vaults")
        return str(next(c for c in columns if c["name"] == "share_price")["type"])

    before = _share_price_type()
    assert "NUMERIC" in before.upper(), "expected the un-migrated SQLite affinity"

    database.migrate()

    state = database.diagnose_migration_state()
    assert state["current_revision"] == state["head_revision"]

    after = _share_price_type()
    assert after != before
    assert "NUMERIC" not in after.upper(), (
        "c3f1b8d67e22's upgrade() must have converted this column to TEXT "
        "affinity -- it did not run"
    )


def test_diagnose_changes_nothing(db):
    """It runs against production databases; it must be read-only."""
    SQLModel.metadata.create_all(db)
    _stamp(db, database.BASELINE_REVISION)

    first = database.diagnose_migration_state()
    second = database.diagnose_migration_state()
    assert first == second
    assert first["current_revision"] == database.BASELINE_REVISION
