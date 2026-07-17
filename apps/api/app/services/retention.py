"""Storage retention (the janitor).

This runs INDEPENDENTLY of collection, and that independence is the whole point.
Retention used to live inside the collector's post-process block, which created a
deadlock: once the volume filled, `collect_once` died on DiskFull, so the prune
that would have freed the space never ran, so the volume stayed full, so the feed
froze indefinitely. Pruning must never be downstream of a healthy collection.

Ordering here is deliberate and tuned for recovery on an already-full disk:

  1. Alerts by age      - biggest, cheapest, least valuable table.
  2. Time series by age - plain indexed DELETE, no temp-file spill.
  3. VACUUM             - makes the freed space reusable by new inserts.
  4. Per-market row cap - uses a window function, which SPILLS TO pgsql_tmp and
                          therefore needs free space to run at all. It has to come
                          after the vacuum, never before.

Steps 1-2 use chunked, individually-committed DELETEs. One giant DELETE would
build a huge transaction and a matching pile of WAL, which on a nearly-full volume
is how you turn a recoverable situation into an unrecoverable one.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlmodel import Session

# Tables pruned by age. `market_alerts` belongs here: it is derived, append-only,
# rewritten every pass for every tagged market, and only the newest ~100 rows are
# ever read. Leaving it out is what filled the production volume.
_AGE_PRUNED = (
    "market_snapshots",
    "orderbook_snapshots",
    "metric_scores",
    "trade_flow_snapshots",
)

# Tables carrying a per-market row cap (the secondary guard against one market
# growing pathologically between age prunes).
_ROW_CAPPED = ("market_snapshots", "orderbook_snapshots", "metric_scores")

# Rows per DELETE statement. Small enough to keep each transaction and its WAL
# cheap on a full disk; large enough that pruning millions of rows still ends.
_CHUNK = 20_000

# Hard stop so a miscounted rowcount can never spin forever.
_MAX_CHUNKS = 10_000


def _is_postgres(session: Session) -> bool:
    return session.get_bind().dialect.name == "postgresql"


def _chunked_delete(session: Session, table: str, where: str, params: dict) -> int:
    """DELETE matching rows in committed chunks. Returns rows removed.

    Deletes by primary key so the statement is portable (Postgres `ctid` tricks
    are faster but SQLite has no equivalent, and the tests run on SQLite).
    """
    removed = 0
    for _ in range(_MAX_CHUNKS):
        result = session.execute(
            text(
                f"DELETE FROM {table} WHERE id IN ("
                f"  SELECT id FROM {table} WHERE {where} LIMIT :chunk"
                f")"
            ),
            {**params, "chunk": _CHUNK},
        )
        session.commit()
        n = result.rowcount or 0
        removed += n
        if n < _CHUNK:
            break
    return removed


def prune_by_age(session: Session, table: str, cutoff: datetime) -> int:
    return _chunked_delete(session, table, "timestamp < :cutoff", {"cutoff": cutoff})


def prune_alerts_by_age(session: Session, keep_hours: int) -> int:
    if keep_hours <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(hours=keep_hours)
    return prune_by_age(session, "market_alerts", cutoff)


def prune_snapshots_by_age(session: Session, keep_days: int) -> int:
    if keep_days <= 0:
        return 0  # keep everything
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    return sum(prune_by_age(session, table, cutoff) for table in _AGE_PRUNED)


def prune_snapshots(session: Session, keep_per_market: int) -> int:
    """Keep only the newest `keep_per_market` rows per market.

    The inner subquery MUST be aliased (`AS ranked`). Without it Postgres raises
    "subquery in FROM must have an alias" — which it silently did in production
    for the life of this function, because the tests only ever ran SQLite, and
    SQLite accepts the unaliased form.
    """
    if keep_per_market <= 0:
        return 0
    removed = 0
    for table in _ROW_CAPPED:
        result = session.execute(
            text(
                f"""
                DELETE FROM {table} WHERE id IN (
                    SELECT id FROM (
                        SELECT id, ROW_NUMBER() OVER (
                            PARTITION BY market_id ORDER BY timestamp DESC
                        ) AS rn FROM {table}
                    ) AS ranked WHERE rn > :keep
                )
                """
            ),
            {"keep": keep_per_market},
        )
        removed += result.rowcount or 0
        session.commit()
    return removed


def vacuum(engine) -> None:  # noqa: ANN001
    """Reclaim dead tuples so freed rows become reusable space.

    On Postgres a DELETE only marks tuples dead; without a vacuum the table keeps
    extending and the volume keeps filling even as rows are pruned. VACUUM cannot
    run inside a transaction block, hence the AUTOCOMMIT connection.

    Plain VACUUM (not FULL) is deliberate: FULL rewrites the table and needs ~2x
    its size in free space, which is exactly what we do not have when this matters.
    """
    dialect = engine.dialect.name
    with engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
        if dialect == "sqlite":
            conn.execute(text("VACUUM"))
            return
        for table in (*_AGE_PRUNED, "market_alerts"):
            conn.execute(text(f"VACUUM (ANALYZE) {table}"))


def database_size(engine) -> dict:  # noqa: ANN001
    """Total and per-table bytes on disk.

    Railway bills volumes on bytes *used*, not provisioned, so this is the number
    that shows up on the invoice — and it is the one plain VACUUM does not move.
    """
    if engine.dialect.name != "postgresql":
        return {"total_bytes": None, "tables": {}}
    with engine.connect() as conn:
        total = conn.execute(text("SELECT pg_database_size(current_database())")).scalar()
        rows = conn.execute(
            text(
                """
                SELECT relname, pg_total_relation_size(relid) AS bytes
                FROM pg_stat_user_tables ORDER BY bytes DESC
                """
            )
        ).all()
    return {"total_bytes": total, "tables": {r.relname: r.bytes for r in rows}}


def vacuum_full(engine, tables: tuple[str, ...] | None = None) -> dict:  # noqa: ANN001
    """Rewrite tables to hand dead space back to the OS. One-time reclaim.

    Deliberately NOT part of the janitor loop. VACUUM FULL takes an ACCESS
    EXCLUSIVE lock for the duration of the rewrite — every read and write against
    that table blocks until it finishes — so it belongs in a maintenance window,
    not on a 15-minute timer.

    It also needs roughly the table's own size in free space to build the new copy,
    which is why this cannot be the tool that rescues a volume that is already full.
    Prune first, confirm headroom, then call this.
    """
    if engine.dialect.name != "postgresql":
        return {"skipped": "vacuum full is postgres-only", "reclaimed_bytes": 0}
    targets = tables or (*_AGE_PRUNED, "market_alerts")
    before = database_size(engine)
    errors: list[str] = []
    with engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
        for table in targets:
            try:
                conn.execute(text(f"VACUUM (FULL, ANALYZE) {table}"))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{table}: {type(exc).__name__}: {exc}")
    after = database_size(engine)
    reclaimed = (before["total_bytes"] or 0) - (after["total_bytes"] or 0)
    return {
        "before_bytes": before["total_bytes"],
        "after_bytes": after["total_bytes"],
        "reclaimed_bytes": reclaimed,
        "tables": after["tables"],
        "errors": errors,
    }


def run_retention(
    session: Session,
    engine,  # noqa: ANN001
    *,
    keep_days: int,
    keep_per_market: int,
    alert_keep_hours: int,
    do_vacuum: bool = True,
) -> dict:
    """One full janitor pass. Ordered so it can recover an already-full volume.

    Each stage is independent: a failure in one is recorded and the rest still
    run, because on a full disk the later stages are often the ones that free the
    space the earlier ones needed.
    """
    stats: dict = {"alerts": 0, "aged": 0, "capped": 0, "vacuumed": False, "errors": []}

    # 1. Alerts first: the largest and least valuable table, and a plain indexed
    #    DELETE that needs no temp space.
    try:
        stats["alerts"] = prune_alerts_by_age(session, alert_keep_hours)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        stats["errors"].append(f"alerts: {type(exc).__name__}: {exc}")

    # 2. Age-based time-series prune: also index-driven, no window function.
    try:
        stats["aged"] = prune_snapshots_by_age(session, keep_days)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        stats["errors"].append(f"age: {type(exc).__name__}: {exc}")

    # 3. Vacuum before the row cap: the cap's window function spills to temp files
    #    and will fail with DiskFull unless this has already freed space.
    if do_vacuum:
        try:
            vacuum(engine)
            stats["vacuumed"] = True
        except Exception as exc:  # noqa: BLE001
            stats["errors"].append(f"vacuum: {type(exc).__name__}: {exc}")

    # 4. Row cap last, for the reason above.
    try:
        stats["capped"] = prune_snapshots(session, keep_per_market)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        stats["errors"].append(f"cap: {type(exc).__name__}: {exc}")

    return stats
