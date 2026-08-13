"""Database engine + session helpers.

Uses SQLModel/SQLAlchemy. SQLite by default for the MVP, but all models avoid
SQLite-only types so the schema ports cleanly to PostgreSQL / TimescaleDB.
"""
from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import Column, DateTime, Index, Integer, MetaData, String, Table, event, inspect, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, SQLModel, create_engine

from .config import settings
from .v1.observability.logging import get_logger, log_event

# `DB_ERRORS_TOTAL` is imported lazily inside the functions that use it rather
# than at module level: `v1.observability.metrics` transitively imports
# `v1.risk.rules` -> `v1.risk.context` -> `v1.runtime_auth`, and
# `runtime_auth` imports `get_session` from this module -- a module-level
# import here would form an import cycle. Both modules are fully initialized
# by the time either `get_session` or `init_db` actually runs.

_log = get_logger(__name__)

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
# DEFAULT so pre-existing rows get a sensible value.
#
# FROZEN. This was the stand-in for a migration tool; Alembic now owns schema
# change (see migrate()). The map survives only to bring a pre-Alembic database
# up to the baseline before it is stamped. Do not add entries — write a revision.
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


# The revision whose schema is exactly what `create_all` + `ensure_schema`
# produced before Alembic existed. A database that predates Alembic is stamped
# with this instead of replaying it — the tables are already there.
BASELINE_REVISION = "8f4d964c1df5"

# Exactly the tables that existed at BASELINE_REVISION. Frozen: it describes a
# historical point, not the current model set, so it never needs updating.
#
# Adoption must build *this* set and no more. Using the live metadata instead
# would create every table models.py currently declares — including ones added by
# later revisions — and then stamp the database as being at the baseline, so the
# very next `upgrade` would try to create them a second time and fail the boot.
_BASELINE_TABLES = frozenset({
    "agent_trading_accounts", "audit_events", "auth_nonces", "execution_fills",
    "execution_intents", "market_alerts", "market_snapshots", "markets", "metric_scores",
    "orderbook_snapshots", "paper_vault_snapshots", "paper_vaults",
    "position_reconciliations", "strategy_fee_accruals", "strategy_listings",
    "tracked_wallets", "trade_flow_snapshots", "user_sessions", "venues",
    "wallet_cashflows", "wallet_cohort_members", "wallet_cohorts", "wallet_coin_scores",
    "wallet_fill_events", "wallet_position_snapshots", "wallet_scores", "wallet_snapshots",
    "wallet_trade_episodes",
})


def _create_baseline_tables(target_engine) -> None:
    """Create missing pre-Alembic tables at their historical baseline shape.

    Most baseline models have not gained columns since adoption was introduced.
    ``audit_events`` has, so using today's live model for a missing historical
    table would create Phase 1 columns before the Phase 1 revision runs and make
    the migration doctor correctly report a partial revision.
    """
    historical = MetaData()
    audit_events = Table(
        "audit_events",
        historical,
        Column("id", Integer(), primary_key=True, nullable=False),
        Column("timestamp", DateTime(), nullable=False),
        Column("actor_address", String(), nullable=False),
        Column("action", String(), nullable=False),
        Column("resource_type", String(), nullable=False),
        Column("resource_id", String(), nullable=False),
        Column("outcome", String(), nullable=False),
        Column("request_id", String(), nullable=False),
        Column("metadata_json", String(), nullable=False),
    )
    Index("ix_audit_events_action", audit_events.c.action)
    Index("ix_audit_events_actor_address", audit_events.c.actor_address)
    Index("ix_audit_events_timestamp", audit_events.c.timestamp)
    historical.create_all(target_engine, checkfirst=True)

    markets_pre_existing = "markets" in set(inspect(target_engine).get_table_names())
    auth_nonces_pre_existing = "auth_nonces" in set(inspect(target_engine).get_table_names())
    SQLModel.metadata.create_all(
        target_engine,
        tables=[
            table
            for name, table in SQLModel.metadata.tables.items()
            if name in _BASELINE_TABLES and name != "audit_events"
        ],
    )
    # ws2admin0001 (Phase 6 WS2) adds ``markets.admin_disabled``. The pre-Alembic
    # baseline predates that revision, but ``markets`` is a baseline table built
    # from today's live model above, so a *freshly created* baseline ``markets``
    # would wrongly carry the column and make the migration doctor correctly
    # report ws2admin0001 as a partial revision (column present, its tables
    # absent). Strip it so the synthetic baseline matches the true historical
    # shape — but only from a ``markets`` table we just created here, never from a
    # pre-existing one (a real adopted DB keeps whatever columns it already has).
    if not markets_pre_existing:
        markets_columns = {c["name"] for c in inspect(target_engine).get_columns("markets")}
        if "admin_disabled" in markets_columns:
            with target_engine.begin() as conn:
                conn.execute(text("ALTER TABLE markets DROP COLUMN admin_disabled"))
    # live08authhard01 (Plan 5) adds the hardened-challenge columns to the
    # pre-Alembic ``auth_nonces`` baseline table. A freshly-created baseline
    # built from today's model would wrongly carry them and make live08 re-add
    # (and fail on) columns that already exist — strip them so the synthetic
    # baseline matches the true historical shape (never from a pre-existing DB).
    if not auth_nonces_pre_existing:
        an_columns = {c["name"] for c in inspect(target_engine).get_columns("auth_nonces")}
        _an_added = ("domain", "origin", "action", "issued_at", "content_hash", "session_ref")
        if any(col in an_columns for col in _an_added):
            with target_engine.begin() as conn:
                # Drop the dependent index before its column (SQLite requirement).
                conn.execute(text("DROP INDEX IF EXISTS ix_auth_nonces_content_hash"))
                for col in _an_added:
                    if col in an_columns:
                        conn.execute(text(f"ALTER TABLE auth_nonces DROP COLUMN {col}"))

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def _alembic_config():
    from alembic.config import Config

    cfg = Config(str(_ALEMBIC_INI))
    # Config() resolves script_location relative to the *process* cwd, which for
    # the container is not apps/api. Pin it to the file we just located.
    cfg.set_main_option("script_location", str(_ALEMBIC_INI.parent / "alembic"))
    return cfg


def repository_alembic_heads() -> list[str]:
    """Every Alembic head revision defined by the repository's migration scripts.

    Read from the migration files themselves (never a hardcoded revision), so
    callers follow the real head across future migrations.
    """
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory.from_config(_alembic_config())
    return list(scripts.get_heads())


def repository_alembic_head() -> str:
    """The single current repository migration head.

    Fails clearly (never silently) when the repository has zero heads or a
    branched history with more than one head, so a release gate can compare the
    database's current revision to a definite, derived target.
    """
    heads = repository_alembic_heads()
    if len(heads) == 0:
        raise AssertionError(
            "no Alembic head revision found in the repository migrations"
        )
    if len(heads) > 1:
        raise AssertionError(
            f"multiple Alembic head revisions found ({len(heads)}): "
            f"{sorted(heads)}; the migration history must resolve to a single head"
        )
    return heads[0]


def _objects_created_by(script) -> set[str]:
    """Schema objects a revision's upgrade() adds, read from its source.

    Returns a set of opaque identifiers — `"table"` and `"table.column"` — so a
    caller can ask "does the database already have all of this?" without caring
    which flavour of DDL produced it.

    Parsed with `ast` rather than executed: determining what a migration *would*
    do must not require running it against a live database.

    Columns matter as much as tables. A `create_all` bootstrap produces both, so
    a repair that only understood `create_table` would stamp past the table
    migrations and then still die on the first `add_column` — which is exactly
    how this failed the first time it was tested.
    """
    import ast

    try:
        source = Path(script.path).read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, SyntaxError):
        return set()

    def call_name(node: ast.Call) -> str:
        func = node.func
        return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")

    def first_string(node: ast.Call) -> str | None:
        if node.args and isinstance(node.args[0], ast.Constant):
            value = node.args[0].value
            return value if isinstance(value, str) else None
        return None

    def column_name(node: ast.Call) -> str | None:
        """Pull "x" out of an `sa.Column("x", ...)` argument."""
        for arg in node.args:
            if isinstance(arg, ast.Call) and call_name(arg) == "Column":
                return first_string(arg)
        return None

    created: set[str] = set()

    # `with op.batch_alter_table("t") as batch_op:` — the table name lives on the
    # with-item, and the add_column calls are nested inside its body.
    batch_bodies: list[ast.AST] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            ctx = item.context_expr
            if isinstance(ctx, ast.Call) and call_name(ctx) == "batch_alter_table":
                table = first_string(ctx)
                if not table:
                    continue
                batch_bodies.extend(node.body)
                for inner in node.body:
                    for sub in ast.walk(inner):
                        if isinstance(sub, ast.Call) and call_name(sub) == "add_column":
                            column = column_name(sub)
                            if column:
                                created.add(f"{table}.{column}")

    batch_ids = {id(n) for body in batch_bodies for n in ast.walk(body)}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = call_name(node)
        if name == "create_table":
            table = first_string(node)
            if table:
                created.add(table)
        elif name == "add_column" and id(node) not in batch_ids:
            # Top-level form: op.add_column("table", sa.Column("col", ...))
            table = first_string(node)
            column = column_name(node)
            if table and column:
                created.add(f"{table}.{column}")

    return created


def _existing_objects(inspector) -> set[str]:
    """The same identifier vocabulary, read from the live database."""
    objects: set[str] = set()
    for table in inspector.get_table_names():
        objects.add(table)
        for column in inspector.get_columns(table):
            objects.add(f"{table}.{column['name']}")
    return objects


def _model_column_drift(eng) -> bool:
    """Whether any EXISTING column differs from what today's models declare.

    ``_full_model_schema_present`` only proves every table/column NAME exists,
    and infers from that a ``create_all`` bootstrap against current models. That
    inference fails on a long-lived database: the names have existed since the
    beginning while a column TYPE may still be stale, so a create-less revision
    that exists precisely to fix that type was judged "already applied" and
    stamped past without running. Observed in production, where an epoch-ms
    column stayed INTEGER while Alembic reported the widening at head.

    Autogenerate answers the question the name check cannot: does the live
    schema actually match the models? Only ``modify_*`` entries matter here --
    additions belong to ordinary pending revisions, not to a create-less one --
    so extra tables/indexes never make this noisy. Fails SAFE: if the comparison
    cannot run, report drift so the migration is executed rather than skipped.
    """
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    try:
        with eng.connect() as connection:
            diffs = compare_metadata(
                MigrationContext.configure(connection), SQLModel.metadata
            )
    except Exception:  # noqa: BLE001 - unprovable match => assume drift
        return True
    for diff in diffs:
        for item in (diff if isinstance(diff, list) else [diff]):
            if isinstance(item, tuple) and str(item[0]).startswith("modify_"):
                return True
    return False


def _full_model_schema_present(existing: set[str]) -> bool:
    """Whether every table and column in today's models.py already exists.

    The only positive, terminal-case evidence available that a create-less
    (data-only) revision is safe to stamp past rather than run: a database
    that already has *every* table and column today's SQLModel metadata
    declares can only have gotten that way via a `create_all` bootstrap run
    against the current models — which, for the SQLite exact-decimal case,
    already uses the post-migration column types (``PreciseNumeric`` declares
    TEXT affinity on SQLite directly). A database that is genuinely mid-chain
    (e.g. incrementally migrated up to the revision right before a data-only
    migration) will be missing at least the tables/columns later revisions
    add, so this check correctly returns False for it.
    """
    for table in SQLModel.metadata.tables.values():
        if table.name not in existing:
            return False
        for column in table.columns:
            if f"{table.name}.{column.name}" not in existing:
                return False
    return True


def diagnose_migration_state(target_engine=None) -> dict:
    """Report where the database actually is, without changing anything.

    Exists because the failure this guards against is silent: a database stamped
    at one revision while already holding tables from a later one fails
    `upgrade` with "table already exists", and the useful information — *which*
    revision, *which* tables — is nowhere in that error.

    ``target_engine`` (WS4 restore-verify) lets a caller point the diagnosis at
    an arbitrary engine — e.g. one bound to a freshly restored verification
    database — instead of the process's live ``engine``. It defaults to the
    live engine, so every existing caller is unchanged. Read-only either way.
    """
    from alembic.script import ScriptDirectory
    from alembic.runtime.migration import MigrationContext

    eng = target_engine if target_engine is not None else engine
    cfg = _alembic_config()
    scripts = ScriptDirectory.from_config(cfg)
    inspector = inspect(eng)
    tables = set(inspector.get_table_names())
    existing = _existing_objects(inspector)

    with eng.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()

    pending: list[dict] = []
    if current is not None:
        for script in scripts.iterate_revisions("head", current):
            if script.revision == current:
                continue
            creates = _objects_created_by(script)
            present = creates & existing
            pending.append({
                "revision": script.revision,
                "doc": (script.doc or "").strip(),
                "creates": sorted(creates),
                "already_present": sorted(present),
                # partial: the dangerous middle. Some objects exist and some do
                # not, so neither running nor skipping is safe.
                "partial": bool(present) and present != creates,
            })
        pending.reverse()  # oldest first, the order they would apply

        # fully_applied: for a revision that creates objects, everything it adds
        # already existing means running it would fail and stamping past it is
        # correct. A revision with no detectable creates (e.g. c3f1b8d67e22, a
        # data-only affinity conversion with no create_table/add_column) is the
        # dangerous case: `_objects_created_by` cannot tell "nothing to detect
        # because this is a pure ALTER with no schema-shape signature" from
        # "nothing detected yet because this genuinely hasn't run." Treating
        # every create-less revision as vacuously applied would silently skip a
        # data-only migration that is genuinely still pending on a perfectly
        # ordinary, non-anomalous database.
        #
        # So a create-less revision only counts as fully_applied when there is
        # positive evidence the schema is already ahead of it:
        #   - a LATER revision (closer to head) whose creates are themselves
        #     fully present — the create_all-ahead scenario this doctor exists
        #     for always leaves that trail, because create_all makes every
        #     table at once, not just the ones up to some data-only revision; or
        #   - for a create-less revision with no later revision to look ahead to
        #     (it is the terminal segment of the pending chain), the live schema
        #     matching today's full model set — the only positive signal left
        #     when there is nothing downstream to point at.
        later_evidence = False
        for entry in reversed(pending):
            creates = set(entry["creates"])
            present = set(entry["already_present"])
            if creates:
                entry["fully_applied"] = present == creates
                if entry["fully_applied"]:
                    later_evidence = True
            else:
                entry["fully_applied"] = later_evidence or (
                    _full_model_schema_present(existing)
                    and not _model_column_drift(eng)
                )

    return {
        "current_revision": current,
        "head_revision": scripts.get_current_head(),
        "table_count": len(tables),
        "has_alembic_version": "alembic_version" in tables,
        "pending": pending,
    }


class PartialMigrationState(RuntimeError):
    """A revision is half-applied; neither running nor skipping it is safe."""


def _repair_stamped_but_ahead(cfg) -> None:
    """Stamp past revisions whose tables the database already has.

    The situation this handles: a database stamped at the baseline that already
    contains tables a later revision creates — which happens when someone ran
    `create_all` before Alembic owned the schema. A plain `upgrade` then dies on
    "table already exists" and the deployment crash-loops.

    Only *fully* applied revisions are stamped past. A revision where some of its
    tables exist and some do not is refused outright: stamping past it would
    leave the missing tables absent forever, and running it would fail on the
    ones present. That state needs a human, so it raises with the specifics
    rather than guessing.
    """
    from alembic import command

    state = diagnose_migration_state()
    if state["current_revision"] is None:
        return

    partial = [p for p in state["pending"] if p["partial"]]
    if partial:
        detail = "; ".join(
            f"{p['revision']} ({p['doc']}): has {p['already_present']}, missing "
            f"{sorted(set(p['creates']) - set(p['already_present']))}"
            for p in partial
        )
        raise PartialMigrationState(
            "the database is part-way through a migration and cannot be repaired "
            f"automatically: {detail}. Inspect it against the revision before "
            "stamping or applying anything."
        )

    # Stamp forward over the leading run of already-applied revisions only.
    # Stopping at the first not-yet-applied revision keeps this from skipping a
    # later one that happens to share a table name.
    stamped_to: str | None = None
    for entry in state["pending"]:
        if not entry["fully_applied"]:
            break
        stamped_to = entry["revision"]

    if stamped_to is not None:
        log_event(
            _log, "INFO", "db.migration.stamped_ahead",
            "schema already contains tables through the given revision; "
            "stamping past it rather than re-creating them",
            stamped_to=stamped_to,
        )
        with engine.begin() as connection:
            cfg.attributes["connection"] = connection
            command.stamp(cfg, stamped_to)


def migrate() -> None:
    """Bring the schema to head, adopting a pre-Alembic database if needed.

    The adoption path matters for the deployed Postgres: it already holds the
    baseline schema but has no alembic_version table, so a plain `upgrade` would
    try to CREATE TABLE over live data. We reproduce today's exact bootstrap
    (create_all + ensure_schema) so the database provably matches the baseline,
    stamp it, and let Alembic own every change from that point on.

    A database that *is* stamped but already holds later tables is repaired by
    `_repair_stamped_but_ahead` before the upgrade runs.
    """
    from alembic import command

    cfg = _alembic_config()
    tables = set(inspect(engine).get_table_names())
    adopt = bool(tables) and "alembic_version" not in tables
    if adopt:
        # Only an already-populated database gets stamped. Stamping an empty one
        # would assert the baseline is applied when nothing has been created,
        # leaving `upgrade` with nothing to do and the schema empty.
        _create_baseline_tables(engine)
        ensure_schema()
        log_event(
            _log, "INFO", "db.migration.adopting_baseline",
            "adopting pre-Alembic database; stamping baseline",
        )
    # Hand Alembic this engine's connection rather than letting env.py construct
    # one from the URL, so the migration provably runs against the same database
    # the application just inspected.
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        if adopt:
            command.stamp(cfg, BASELINE_REVISION)

    # After adoption (or on an already-stamped database), reconcile the recorded
    # revision against the tables that actually exist before upgrading.
    if tables:
        _repair_stamped_but_ahead(cfg)

    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")


def init_db(max_attempts: int = 12, delay: float = 2.5) -> None:
    # Import models so they are registered on SQLModel.metadata before migrating.
    from . import models  # noqa: F401
    from .v1.observability.metrics import DB_ERRORS_TOTAL

    # A managed Postgres can still be booting when the API starts (or briefly
    # unreachable). Retry transient connection failures instead of crash-looping
    # the container; a genuine misconfig still fails loudly after the budget.
    last: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            migrate()
            return
        except OperationalError as exc:
            last = exc
            DB_ERRORS_TOTAL.labels(op="migrate").inc()
            log_event(
                _log, "WARNING", "db.migration.not_ready",
                "database not ready; retrying",
                attempt=attempt, max_attempts=max_attempts,
                error_code=type(exc).__name__, retry_delay_seconds=delay,
            )
            time.sleep(delay)
    raise last  # type: ignore[misc]


def get_session() -> Iterator[Session]:
    from .v1.observability.metrics import DB_ERRORS_TOTAL

    with Session(engine) as session:
        try:
            yield session
        except OperationalError:
            DB_ERRORS_TOTAL.labels(op="connect").inc()
            raise
