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

from sqlalchemy import delete, text
from sqlmodel import Session, select

from ..models import TrackedWallet, WalletPositionSnapshot, WalletSnapshot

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

# Wallet-intelligence tables, which grow every collection pass and were never
# pruned. `wallet_scores` is purely derived (latest-per-wallet only is read); the
# two snapshot tables are the scoring inputs and get a trailing-window prune with
# an observation floor.
_WALLET_HISTORY = ("wallet_snapshots", "wallet_position_snapshots")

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


def prune_agent_runtime(session: Session, keep_days: int, metric_keep_days: int = 0) -> int:
    """Prune the agent runtime's append-only tables.

    These are the Launchpad's high-write surface: a deployment evaluating hourly
    across a handful of markets writes runs, decisions, activity events and a
    metric snapshot on every cycle, forever. Left unbounded they would repeat the
    market_alerts mistake that filled the production volume — derived rows nobody
    reads past the newest page, accumulating at machine speed.

    Deliberately NOT pruned:
      * agent_deployments — one row per deployment, and the approval record.
      * agent_position_snapshots with status 'open' — live portfolio state.
      * agent_alerts — small, and the operational history a user needs after an
        incident. Aged out on the same window as everything else.

    Decision evidence goes with its decision: a DecisionSource whose decision has
    been pruned is unreachable, so orphans are cleared in the same pass.
    """
    if keep_days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    removed = 0

    # Evidence first, so a decision is never deleted out from under rows that
    # point at it — an orphaned DecisionSource would be undiagnosable.
    removed += _chunked_delete(
        session,
        "decision_sources",
        "decision_id IN (SELECT id FROM agent_decisions WHERE created_at < :cutoff)",
        {"cutoff": cutoff},
    )
    # Each table's own age column: most use `created_at`, but a run is dated by
    # when it started. prune_by_age assumes `timestamp`, which none of these have.
    for table, column in (
        ("agent_decisions", "created_at"),
        ("agent_activity_events", "created_at"),
        ("agent_runs", "started_at"),
        ("agent_alerts", "created_at"),
    ):
        removed += _chunked_delete(session, table, f"{column} < :cutoff", {"cutoff": cutoff})

    # Closed positions are history; open ones are live state and must survive.
    removed += _chunked_delete(
        session,
        "agent_position_snapshots",
        "status = 'closed' AND timestamp < :cutoff",
        {"cutoff": cutoff},
    )

    # Agent messages have the same append-only shape as everything above, but
    # they are additionally *pointed at* by decision_sources.message_id. A message
    # is therefore only prunable once no surviving decision cites it — otherwise
    # an evidence row would render as "another agent said something" with the
    # something gone, which is worse than having no record at all.
    removed += _chunked_delete(
        session,
        "agent_messages",
        "created_at < :cutoff AND id NOT IN ("
        "SELECT message_id FROM decision_sources WHERE message_id IS NOT NULL)",
        {"cutoff": cutoff},
    )

    # Metrics get their own, longer window: they are small, one row per cycle,
    # and they are what draws the equity curve a user expects to keep.
    metric_cutoff = datetime.now(timezone.utc) - timedelta(
        days=metric_keep_days or keep_days * 4
    )
    removed += _chunked_delete(
        session, "agent_metric_snapshots", "timestamp < :cutoff", {"cutoff": metric_cutoff}
    )
    return removed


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


def prune_wallet_scores(session: Session) -> int:
    """Keep only the newest score per wallet.

    A score row is written for every wallet on every collection pass and only the
    latest is ever read (see `latest_scores`), so every older row is dead weight.
    Rows tied at the newest timestamp are all kept — harmless, the reader dedups.
    """
    removed = 0
    for _ in range(_MAX_CHUNKS):
        result = session.execute(
            text(
                """
                DELETE FROM wallet_scores WHERE id IN (
                    SELECT ws.id FROM wallet_scores ws
                    JOIN (
                        SELECT wallet_id, MAX(timestamp) AS mt
                        FROM wallet_scores GROUP BY wallet_id
                    ) latest
                      ON ws.wallet_id = latest.wallet_id AND ws.timestamp < latest.mt
                    LIMIT :chunk
                )
                """
            ),
            {"chunk": _CHUNK},
        )
        session.commit()
        n = result.rowcount or 0
        removed += n
        if n < _CHUNK:
            break
    # Coin-specialist scores are likewise fully derived. Keep one row for each
    # wallet/coin pair; source fill events and episodes remain immutable.
    for _ in range(_MAX_CHUNKS):
        result = session.execute(
            text(
                """
                DELETE FROM wallet_coin_scores WHERE id IN (
                    SELECT wcs.id FROM wallet_coin_scores wcs
                    JOIN (
                        SELECT wallet_id, coin, MAX(timestamp) AS mt
                        FROM wallet_coin_scores GROUP BY wallet_id, coin
                    ) latest
                      ON wcs.wallet_id = latest.wallet_id
                     AND wcs.coin = latest.coin
                     AND wcs.timestamp < latest.mt
                    LIMIT :chunk
                )
                """
            ),
            {"chunk": _CHUNK},
        )
        session.commit()
        n = result.rowcount or 0
        removed += n
        if n < _CHUNK:
            break
    return removed


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def prune_wallet_history(session: Session, keep_days: int, min_keep: int) -> int:
    """Trailing-window prune of wallet observations, never below `min_keep` obs.

    Deletes account and position snapshots older than the window, but for each
    wallet always retains at least its `min_keep` most recent observations so
    scoring (which needs that many) never starves — a wallet observed sparsely
    keeps everything it has. Positions share timestamps with account snapshots, so
    one boundary governs both tables.
    """
    if keep_days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc) - timedelta(days=keep_days)
    wallet_ids = list(session.exec(select(TrackedWallet.id)).all())
    removed = 0
    for wid in wallet_ids:
        # ORM select (not raw SQL) so the timestamps come back as datetimes rather
        # than SQLite's stored ISO strings.
        recent = session.exec(
            select(WalletSnapshot.timestamp)
            .where(WalletSnapshot.wallet_id == wid)
            .distinct()
            .order_by(WalletSnapshot.timestamp.desc())
            .limit(min_keep)
        ).all()
        if len(recent) < min_keep:
            continue  # too little history to prune safely
        # Keep a row if it is inside the window OR among the newest min_keep — i.e.
        # delete only when it is older than both bounds. ORM delete (not raw SQL)
        # so the boundary comparison uses SQLAlchemy's datetime handling and is not
        # tripped by SQLite storing naive strings while the boundary is tz-aware.
        boundary = min(cutoff, _as_utc(recent[-1]))
        for model in (WalletSnapshot, WalletPositionSnapshot):
            result = session.execute(
                delete(model).where(model.wallet_id == wid, model.timestamp < boundary)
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
        for table in (
            *_AGE_PRUNED, "market_alerts", "wallet_scores", "wallet_coin_scores",
            "wallet_fill_events", "wallet_trade_episodes", *_WALLET_HISTORY,
        ):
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
    wallet_history_days: int = 0,
    wallet_min_keep: int = 24,
    agent_runtime_days: int = 0,
    agent_metric_days: int = 0,
    do_vacuum: bool = True,
) -> dict:
    """One full janitor pass. Ordered so it can recover an already-full volume.

    Each stage is independent: a failure in one is recorded and the rest still
    run, because on a full disk the later stages are often the ones that free the
    space the earlier ones needed.
    """
    stats: dict = {
        "alerts": 0, "aged": 0, "capped": 0, "wallet_scores": 0, "wallet_history": 0,
        "agent_runtime": 0, "vacuumed": False, "errors": [],
    }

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

    # 2b. Wallet intelligence, also plain indexed DELETEs. Scores are pure derived
    #     garbage beyond the latest; the two snapshot tables get a windowed prune
    #     that never dips below the scoring floor.
    try:
        stats["wallet_scores"] = prune_wallet_scores(session)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        stats["errors"].append(f"wallet_scores: {type(exc).__name__}: {exc}")
    try:
        stats["wallet_history"] = prune_wallet_history(session, wallet_history_days, wallet_min_keep)
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        stats["errors"].append(f"wallet_history: {type(exc).__name__}: {exc}")

    # 2c. Agent runtime tables. Same reasoning as alerts: derived, append-only,
    #     written every cycle, and only the newest page is ever read.
    try:
        stats["agent_runtime"] = prune_agent_runtime(
            session, agent_runtime_days, agent_metric_days
        )
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        stats["errors"].append(f"agent_runtime: {type(exc).__name__}: {exc}")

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
