"""Database engine + session helpers.

Uses SQLModel/SQLAlchemy. SQLite by default for the MVP, but all models avoid
SQLite-only types so the schema ports cleanly to PostgreSQL / TimescaleDB.
"""
from __future__ import annotations

import time
from collections.abc import Iterator

from sqlalchemy import event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, create_engine

from .config import settings

_is_sqlite = settings.database_url.startswith("sqlite")
connect_args = {"check_same_thread": False} if _is_sqlite else {}
# pool_pre_ping recycles connections Railway/Postgres may have dropped while idle,
# so the first request after a quiet period doesn't fail on a stale socket.
engine_kwargs: dict = {"connect_args": connect_args, "echo": False}
if not _is_sqlite:
    engine_kwargs.update(pool_pre_ping=True, pool_recycle=1800)
engine = create_engine(settings.database_url, **engine_kwargs)


if _is_sqlite:

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):  # noqa: ANN001
        # WAL lets reads run while a collection is writing; the rest trades a
        # little durability for speed (fine for a regenerated snapshot store).
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.execute("PRAGMA cache_size=-32000")  # ~32 MB page cache
        cur.close()


# Columns added to a table *after* its first release. `create_all` only creates
# missing tables — it never alters existing ones — so on a persistent DB these
# additive columns must be applied by hand. Each entry is idempotent (applied only
# when the column is absent), portable across SQLite and Postgres, and carries a
# DEFAULT so pre-existing rows get a sensible value. This is a deliberately small
# stand-in for a full migration tool; graduate to Alembic if schema churn grows.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "markets": {"asset_class": "VARCHAR DEFAULT 'crypto'"},
    "agent_trading_accounts": {
        "venue_account_index": "INTEGER",
        "venue_api_key_index": "INTEGER",
        "integrator_account_index": "INTEGER",
        "integrator_taker_fee": "INTEGER DEFAULT 0",
        "integrator_maker_fee": "INTEGER DEFAULT 0",
    },
    "execution_intents": {
        "filled_size": "FLOAT DEFAULT 0.0",
        "average_fill_price": "FLOAT",
        "fees_usd": "FLOAT DEFAULT 0.0",
        "last_synced_at": "TIMESTAMP",
    },
    "paper_vault_snapshots": {
        "gross_nav": "FLOAT DEFAULT 100.0",
        "funding_cost_usd": "FLOAT DEFAULT 0.0",
        "execution_cost_usd": "FLOAT DEFAULT 0.0",
        "cost_model": "VARCHAR DEFAULT 'frictionless'",
        "independent_clusters": "FLOAT DEFAULT 0.0",
        "confidence_low": "FLOAT DEFAULT 0.0",
        "confidence_high": "FLOAT DEFAULT 0.0",
        "data_coverage": "FLOAT DEFAULT 0.0",
        "visibility_confidence": "FLOAT DEFAULT 0.0",
        "signal_age_seconds": "FLOAT",
        "expected_cost_bps": "FLOAT DEFAULT 0.0",
        "signal_reason": "VARCHAR DEFAULT ''",
        "model_version": "VARCHAR DEFAULT 'vault-signal-v2.0'",
    },
    "wallet_position_snapshots": {
        "source_event_at": "TIMESTAMP",
        "visibility_confidence": "FLOAT DEFAULT 0.75",
    },
    "wallet_scores": {
        "completed_episodes": "INTEGER DEFAULT 0",
        "active_days": "INTEGER DEFAULT 0",
        "assets_traded": "INTEGER DEFAULT 0",
        "trader_quality_score": "FLOAT DEFAULT 0.0",
        "copyability_score": "FLOAT DEFAULT 0.0",
        "copy_alpha_lcb_pct": "FLOAT",
        "score_confidence": "FLOAT DEFAULT 0.0",
    },
    "wallet_cohorts": {
        "min_trade_episodes": "INTEGER DEFAULT 20",
        "min_active_days": "INTEGER DEFAULT 14",
    },
    "wallet_fill_events": {
        "forward_eligible": "BOOLEAN DEFAULT TRUE",
    },
    "tracked_wallets": {
        "discovery_source": "VARCHAR DEFAULT ''",
        "discovery_rank": "INTEGER",
        "last_discovered_at": "TIMESTAMP",
    },
}


def ensure_schema() -> None:
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if table not in tables:
                continue  # create_all just made it with the column already present
            existing = {c["name"] for c in insp.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def init_db(max_attempts: int = 12, delay: float = 2.5) -> None:
    # Import models so they are registered on SQLModel.metadata before create_all.
    from . import models  # noqa: F401

    # A managed Postgres can still be booting when the API starts (or briefly
    # unreachable). Retry transient connection failures instead of crash-looping
    # the container; a genuine misconfig still fails loudly after the budget.
    last: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            SQLModel.metadata.create_all(engine)
            ensure_schema()
            return
        except OperationalError as exc:
            last = exc
            print(
                f"[db] not ready (attempt {attempt}/{max_attempts}): "
                f"{type(exc).__name__}; retrying in {delay}s"
            )
            time.sleep(delay)
    raise last  # type: ignore[misc]


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
