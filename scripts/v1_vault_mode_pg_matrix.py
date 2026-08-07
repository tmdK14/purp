#!/usr/bin/env python
"""PostgreSQL-16 migration matrix for the V1 vault live-mode contract.

Exercises ``alembic/versions/20260804_0001_v1_vault_live_mode.py`` against a real
PostgreSQL 16 server across five paths, each on its own throwaway database that
is dropped (``DROP DATABASE ... WITH (FORCE)``) afterwards:

  A. Fresh install       -> single head; new CHECKs present; no paper/shadow
                            accepted; restricted_live accepted.
  B. Existing live rows  -> upgrade preserves ids / ownership / timestamps.
  C. Legacy paper/shadow -> archived + disabled (no partial migration), the
                            historical ``mode`` preserved, never auto-activated.
  D. Unknown mode        -> fails safe (aborts) and rolls back cleanly.
  E. Downgrade->upgrade  -> deterministic (single head, CHECKs identical).

Usage::

    python scripts/v1_vault_mode_pg_matrix.py --pg-dsn \
        "postgresql+psycopg2://purp:purp@localhost:5432/postgres"

The ``--pg-dsn`` points at an *admin* database (usually ``postgres``) on the
target server; the matrix creates and drops its own per-path databases from it.

If no ``--pg-dsn`` is supplied (or the server is unreachable) the script prints a
skip notice and exits 0: the PostgreSQL runs happen in CI / the orchestrator,
where a PG-16 service is available. The module always imports cleanly so it can
be collected and reasoned about without a database.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
NEW_REVISION = "v1vaultlive01"
PRE_REVISION = "live14privyauth01"


def _sa():
    import sqlalchemy as sa  # imported lazily so the module loads without SA

    return sa


def _admin_engine(admin_dsn: str):
    sa = _sa()
    return sa.create_engine(admin_dsn, isolation_level="AUTOCOMMIT", future=True)


def _db_url(admin_dsn: str, db_name: str) -> str:
    sa = _sa()
    url = sa.engine.make_url(admin_dsn).set(database=db_name)
    return url.render_as_string(hide_password=False)


def _alembic(db_url: str, *args: str, expect_ok: bool = True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PURP_DATABASE_URL"] = db_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=API_ROOT, env=env, text=True, capture_output=True,
    )
    if expect_ok and result.returncode != 0:
        raise AssertionError(
            f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"
        )
    return result


def _exec(engine, sql: str, **params):
    sa = _sa()
    with engine.begin() as conn:
        return conn.execute(sa.text(sql), params)


def _scalar(engine, sql: str, **params):
    sa = _sa()
    with engine.connect() as conn:
        return conn.execute(sa.text(sql), params).scalar()


def _seed_agent(engine, agent_id: int) -> None:
    # Minimal FK parent for a vault row. This raw INSERT bypasses the ORM, so it
    # must supply every NOT NULL strategy_agents column that has no DB-level
    # server_default: goal_text / status / status_reason / created_at /
    # updated_at (owner_wallet_address / ticker / description / avatar_url /
    # visibility all carry server_defaults and are omitted). 'draft' satisfies
    # ck_strategy_agent_status.
    _exec(
        engine,
        "INSERT INTO strategy_agents"
        " (id, owner_address, name, goal_text, status, status_reason,"
        "  created_at, updated_at)"
        " VALUES (:i, :a, :n, 'seed goal', 'draft', '',"
        "         CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        " ON CONFLICT (id) DO NOTHING",
        i=agent_id, a="0x" + "a" * 40, n=f"agent-{agent_id}",
    )


def _insert_vault(engine, *, agent_id: int, mode: str, status: str = "draft") -> int:
    # Raw INSERT (no ORM defaults), so supply every NOT NULL vault column that
    # lacks a server_default. The eight Numeric(38,18) money columns and the two
    # fee-bps integers take literal 0 (satisfying capacity/total_shares >= 0 and
    # the 0..10000 bps CHECKs); cash_balance and archived carry server_defaults
    # and are omitted. Timestamps are set explicitly (no server_default).
    row = _exec(
        engine,
        "INSERT INTO vaults"
        " (agent_id, name, base_asset, mode, status, capacity, minimum_deposit,"
        "  maximum_deposit_per_user, total_shares, gross_asset_value,"
        "  net_asset_value, share_price, high_water_mark, performance_fee_bps,"
        "  protocol_fee_share_bps, deposits_enabled, withdrawals_enabled,"
        "  created_at, updated_at)"
        " VALUES (:a, :n, 'USDC', :m, :st, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,"
        "         false, false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        " RETURNING id",
        a=agent_id, n=f"vault-{agent_id}", m=mode, st=status,
    )
    return int(row.scalar())


def _check_clause(engine, name: str) -> str:
    return _scalar(
        engine,
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = :n",
        n=name,
    ) or ""


def _single_head(db_url: str) -> None:
    heads = _alembic(db_url, "heads")
    # Exactly one head — a linear migration chain. NEW_REVISION need not BE the
    # head: additive revisions stacked on top of it (e.g. agentdeploylive01) are
    # expected and keep the chain single-headed.
    assert heads.stdout.count("(head)") == 1, heads.stdout
    check = _alembic(db_url, "check", expect_ok=False)
    assert check.returncode == 0, check.stdout + check.stderr


# --- the five paths ---------------------------------------------------------

def path_a_fresh_install(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", "head")
    _single_head(db_url)
    vault_check = _check_clause(engine, "ck_vault_mode")
    assert "restricted_live" in vault_check and "paper" not in vault_check, vault_check
    assert "archived" in vault_check, vault_check
    order_check = _check_clause(engine, "ck_order_execution_mode_simulated")
    assert "restricted_live" in order_check and "paper" not in order_check, order_check
    # Emit the verbatim final PostgreSQL CHECK definitions (pg_get_constraintdef)
    # as the canonical, catalog-inspected evidence for this contract.
    for cname in (
        "ck_vault_mode",
        "ck_vault_archived_never_active",
        "ck_order_execution_mode_simulated",
        "ck_agent_api_key_environment",
    ):
        print(f"  [pg check] {cname} = {_check_clause(engine, cname)}")
    _seed_agent(engine, 1)
    # restricted_live accepted; paper rejected.
    _insert_vault(engine, agent_id=1, mode="restricted_live")
    _seed_agent(engine, 2)
    try:
        _insert_vault(engine, agent_id=2, mode="paper")
        raise AssertionError("A: an active paper vault must be rejected")
    except Exception as exc:  # noqa: BLE001 - any IntegrityError-shaped failure
        if "must be rejected" in str(exc):
            raise
    print("  A fresh install: PASS")


def path_b_existing_live_rows(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", PRE_REVISION)
    _seed_agent(engine, 10)
    vault_id = _insert_vault(engine, agent_id=10, mode="restricted_live", status="active")
    created = _scalar(engine, "SELECT created_at FROM vaults WHERE id = :i", i=vault_id)
    _alembic(db_url, "upgrade", "head")
    row = _exec(
        engine,
        "SELECT agent_id, mode, status, created_at FROM vaults WHERE id = :i",
        i=vault_id,
    ).one()
    assert row.agent_id == 10 and row.mode == "restricted_live", row
    assert row.status == "active" and row.created_at == created, row
    print("  B existing live rows: PASS")


def path_c_legacy_paper_shadow(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", PRE_REVISION)
    _seed_agent(engine, 20)
    _seed_agent(engine, 21)
    paper_id = _insert_vault(engine, agent_id=20, mode="paper", status="active")
    shadow_id = _insert_vault(engine, agent_id=21, mode="shadow", status="draft")
    _alembic(db_url, "upgrade", "head")
    paper = _exec(
        engine, "SELECT mode, status, archived FROM vaults WHERE id = :i", i=paper_id
    ).one()
    # Archived + disabled (moved out of 'active'); historical mode preserved.
    assert paper.archived is True and paper.mode == "paper", paper
    assert paper.status != "active", paper
    shadow = _exec(
        engine, "SELECT mode, archived FROM vaults WHERE id = :i", i=shadow_id
    ).one()
    assert shadow.archived is True and shadow.mode == "shadow", shadow
    _single_head(db_url)
    print("  C legacy paper/shadow archived: PASS")


def path_d_unknown_mode_aborts(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", PRE_REVISION)
    _seed_agent(engine, 30)
    # The pre-revision ck_vault_mode CHECK already forbids any value outside
    # ('paper','shadow','restricted_live'), so a malformed 'wat' row cannot be
    # inserted normally. Drop just that CHECK to simulate a database whose data
    # integrity predates or otherwise escaped the constraint -- exactly the
    # defensive scenario the migration's _abort_on_unknown guard exists for --
    # then prove the upgrade refuses to run and rolls back with no partial work.
    _exec(engine, "ALTER TABLE vaults DROP CONSTRAINT ck_vault_mode")
    _insert_vault(engine, agent_id=30, mode="wat", status="draft")
    result = _alembic(db_url, "upgrade", "head", expect_ok=False)
    assert result.returncode != 0, "D: an unknown mode must abort the upgrade"
    # Rolled back cleanly: still at the pre-revision, migration is not applied.
    current = _alembic(db_url, "current")
    assert PRE_REVISION in current.stdout and NEW_REVISION not in current.stdout, current.stdout
    # No partial migration: the archived column (added first in upgrade()) must
    # have been rolled back, and the original row must be untouched.
    has_archived = _scalar(
        engine,
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE table_name = 'vaults' AND column_name = 'archived'",
    )
    assert has_archived == 0, "D: archived column must not persist (clean rollback)"
    row = _exec(
        engine, "SELECT mode, status FROM vaults WHERE agent_id = 30"
    ).one()
    assert row.mode == "wat" and row.status == "draft", row
    print("  D unknown mode fails safe + rolls back: PASS")


def path_e_downgrade_reupgrade(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", "head")
    first = _check_clause(engine, "ck_vault_mode")
    _alembic(db_url, "downgrade", PRE_REVISION)
    assert "archived" not in _check_clause(engine, "ck_vault_mode")
    _alembic(db_url, "upgrade", "head")
    again = _check_clause(engine, "ck_vault_mode")
    assert first == again, (first, again)
    _single_head(db_url)
    print("  E downgrade -> re-upgrade deterministic: PASS")


_PATHS = [
    ("A", path_a_fresh_install),
    ("B", path_b_existing_live_rows),
    ("C", path_c_legacy_paper_shadow),
    ("D", path_d_unknown_mode_aborts),
    ("E", path_e_downgrade_reupgrade),
]


def run_matrix(admin_dsn: str) -> int:
    admin = _admin_engine(admin_dsn)
    created: list[str] = []
    try:
        for label, fn in _PATHS:
            db_name = f"purp_v1vault_{label.lower()}_{uuid.uuid4().hex[:8]}"
            _exec(admin, f'CREATE DATABASE "{db_name}"')
            created.append(db_name)
            db_url = _db_url(admin_dsn, db_name)
            engine = _sa().create_engine(db_url, future=True)
            try:
                fn(admin, db_url, engine)
            finally:
                engine.dispose()
    finally:
        for db_name in created:
            try:
                _exec(admin, f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"warning: could not drop {db_name}: {exc}\n")
        admin.dispose()
    print("v1_vault_mode PG-16 matrix: ALL PATHS PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pg-dsn",
        default=os.environ.get("PURP_PG_ADMIN_DSN"),
        help="Admin DSN on the target PG-16 server (e.g. .../postgres).",
    )
    args = parser.parse_args(argv)
    if not args.pg_dsn:
        print(
            "SKIP: no --pg-dsn (or PURP_PG_ADMIN_DSN) provided; the PostgreSQL-16 "
            "matrix runs in CI / the orchestrator where a PG service is available."
        )
        return 0
    try:
        _admin_engine(args.pg_dsn).connect().close()
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP: PostgreSQL server unreachable ({exc}); runs in CI/orchestrator.")
        return 0
    return run_matrix(args.pg_dsn)


if __name__ == "__main__":
    raise SystemExit(main())
