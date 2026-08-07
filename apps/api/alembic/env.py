"""Alembic environment, wired to the same settings the app uses.

The URL comes from `settings.database_url` rather than alembic.ini so a migration
run resolves Railway's injected DATABASE_URL identically to the API process. That
matters: the two must never disagree about which database they are pointed at.
"""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlmodel import SQLModel

# `alembic` may be invoked from anywhere; make `app` importable regardless.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# ...and make this alembic directory importable so the migration-only
# ``_legacy_models`` module (frozen paper estate) can be imported below.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.config import settings  # noqa: E402
from app import models  # noqa: E402,F401  (registers every table on the metadata)
from app.trading import models as trading_models  # noqa: E402,F401  (live-trading domain tables)
# Frozen paper-balance investor estate (paper_balances / paper_balance_entries).
# These tables are retained inert for audit; their definitions live outside the
# active app metadata (see the module docstring) and are registered here so
# Alembic history/compare still accounts for them without any app runtime import.
import _legacy_models  # noqa: E402,F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))

target_metadata = SQLModel.metadata


# CHECK constraints created for the postgres dialect only (DB backstops) that are
# intentionally absent from the SQLModel metadata. Includes BOTH the Plan 7
# privy_auth_identities backstop and main's privy_identities backstop (Privy
# reconciliation): both migrations add a postgres-only wallet-format CHECK that
# is deliberately not declared on the dialect-agnostic SQLModel.
_POSTGRES_ONLY_BACKSTOP_CHECKS = frozenset(
    {
        "ck_privy_auth_identity_wallet_format",
        "ck_privy_identities_primary_wallet_format",
    }
)


def _include_object(obj, name, type_, reflected, compare_to) -> bool:  # noqa: ANN001
    """Keep autogenerate focused on tables this app actually owns.

    Without this, running autogenerate against a shared database proposes DROP
    TABLE for anything Alembic does not recognise — including tables belonging to
    other services on the same Postgres instance.
    """
    if type_ == "table" and reflected and name not in target_metadata.tables:
        return False
    # PostgreSQL-only DB-backstop CHECK constraints are created by a migration
    # for the postgres dialect ONLY and are intentionally NOT declared on the
    # dialect-agnostic SQLModel (see live14_privy_auth_identities). Exclude them
    # from autogenerate so ``alembic check`` does not spuriously propose dropping
    # them on PostgreSQL (they are absent on SQLite, so this is a no-op there).
    if type_ == "check_constraint" and reflected and name in _POSTGRES_ONLY_BACKSTOP_CHECKS:
        return False
    return True


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=_include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:  # noqa: ANN001
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=_include_object,
        # SQLite cannot ALTER most columns in place; batch mode rebuilds the
        # table instead, so the same migration runs on dev sqlite and prod
        # Postgres without a dialect fork in every revision.
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # The application hands us its own connection (see database.migrate) so
    # migrations always land on the engine the app is actually using. Building a
    # second engine from the URL here would silently migrate a *different*
    # database whenever the caller had swapped the engine — which is exactly what
    # tests do, and what a future multi-tenant setup would do.
    injected = config.attributes.get("connection")
    if injected is not None:
        _run(injected)
        return
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        _run(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
