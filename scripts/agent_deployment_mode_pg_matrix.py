#!/usr/bin/env python
"""PostgreSQL-16 migration matrix for the Launchpad agent-deployment live-mode contract.

Exercises ``alembic/versions/20260804_0002_agent_deployment_live_mode.py`` against
a real PostgreSQL 16 server across five paths, each on its own throwaway database
that is dropped (``DROP DATABASE ... WITH (FORCE)``) afterwards:

  A. Fresh install       -> single head; new CHECK/default present; only
                            restricted_live accepted; active paper/shadow rows
                            rejected.
  B. Existing live rows  -> upgrade preserves ids / ownership / timestamps /
                            status and the associated venue binding; no archival.
  C. Legacy paper/shadow -> archived + disabled (moved out of 'running'), the
                            historical ``mode`` preserved, never auto-activated,
                            no fabricated venue readiness.
  D. Unknown mode        -> fails safe (aborts) and rolls back cleanly.
  E. Downgrade->upgrade  -> deterministic (single head, CHECKs identical).

Usage::

    python scripts/agent_deployment_mode_pg_matrix.py --pg-dsn \
        "postgresql+psycopg2://postgres:postgres@localhost:5432/postgres"

The ``--pg-dsn`` points at an *admin* database (usually ``postgres``) on the
target server; the matrix creates and drops its own per-path databases from it.
If no ``--pg-dsn`` is supplied (or the server is unreachable) the script prints a
skip notice and exits 0: the PostgreSQL runs happen in CI where a PG-16 service
is available. The module always imports cleanly without a database.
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
NEW_REVISION = "agentdeploylive01"
PRE_REVISION = "v1vaultlive01"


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
    # Minimal FK parent. Supplies every NOT NULL strategy_agents column lacking a
    # server_default (goal_text/status/status_reason/timestamps); the rest carry
    # server_defaults. 'draft' satisfies ck_strategy_agent_status.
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


def _seed_agent_version(engine, agent_id: int) -> int:
    # A deployment needs a version reference (ck_agent_deployment_version_reference).
    # JSON columns take an inline '{}' literal (unknown-type -> json coercion on PG).
    row = _exec(
        engine,
        "INSERT INTO agent_versions"
        " (agent_id, version_number, version_label, strategy_type, strategy_config,"
        "  runtime_protocol_version, system_prompt, model_provider, model_name,"
        "  source_commit, source_repository, changelog, created_at)"
        " VALUES (:a, 1, 'v1', 'rules', '{}',"
        "         '1', 'sys', 'anthropic', 'claude', 'deadbeef', 'repo', 'seed',"
        "         CURRENT_TIMESTAMP)"
        " RETURNING id",
        a=agent_id,
    )
    return int(row.scalar())


def _insert_deployment(
    engine, *, agent_id: int, version_id: int, mode: str,
    status: str = "running", archived: bool = False,
) -> int:
    # Raw INSERT (no ORM defaults): supply every NOT NULL agent_deployments column
    # lacking a server_default. Float/int columns take literal 0; timestamps are
    # explicit; environment/etc. carry server_defaults and are omitted. The
    # `archived` column only exists AFTER this revision, so it is referenced only
    # when archived=True is explicitly requested (Paths B/C seed at PRE_REVISION,
    # where the column does not yet exist; the migration backfills the default).
    archived_col = ", archived" if archived else ""
    archived_val = ", true" if archived else ""
    row = _exec(
        engine,
        "INSERT INTO agent_deployments"
        " (agent_id, agent_version_id, spec_hash, owner_address, idempotency_key,"
        "  mode, status, status_reason, starting_equity_usd, equity_usd,"
        "  peak_equity_usd, day_start_equity_usd, day_started_on,"
        "  evaluation_interval_seconds, consecutive_errors, consecutive_stale_runs,"
        f"  created_at, updated_at{archived_col})"
        " VALUES (:a, :v, 'seedspec', :o, :idem,"
        "         :m, :st, '', 0, 0,"
        "         0, 0, '2026-01-01',"
        "         60, 0, 0,"
        f"         CURRENT_TIMESTAMP, CURRENT_TIMESTAMP{archived_val})"
        " RETURNING id",
        a=agent_id, v=version_id, o="0x" + "b" * 40,
        idem=f"seed-{agent_id}-{mode}", m=mode, st=status,
    )
    return int(row.scalar())


def _seed_binding(engine, agent_id: int) -> int:
    row = _exec(
        engine,
        "INSERT INTO lighter_api_key_bindings"
        " (agent_id, environment, lighter_account_index, lighter_subaccount_index,"
        "  api_key_index, public_key, public_key_fingerprint, signer_service_id,"
        "  registration_status, status, created_at, updated_at)"
        " VALUES (:a, 'testnet', 1, 0, 1, 'pub', 'fp', 'signer',"
        "         'REGISTERED', 'ACTIVE', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        " RETURNING id",
        a=agent_id,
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
    # head: additive revisions stacked on top of it (e.g. svcprincipalown1) are
    # expected and keep the chain single-headed.
    assert heads.stdout.count("(head)") == 1, heads.stdout
    check = _alembic(db_url, "check", expect_ok=False)
    assert check.returncode == 0, check.stdout + check.stderr


# --- the five paths ---------------------------------------------------------

def path_a_fresh_install(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", "head")
    _single_head(db_url)
    mode_check = _check_clause(engine, "ck_agent_deployment_mode")
    assert "restricted_live" in mode_check and "paper" not in mode_check, mode_check
    assert "archived" in mode_check, mode_check
    # Emit the verbatim final PostgreSQL CHECK definitions.
    for cname in (
        "ck_agent_deployment_mode",
        "ck_agent_deployment_archived_never_running",
        "ck_strategy_agent_status",
    ):
        print(f"  [pg check] {cname} = {_check_clause(engine, cname)}")
    _seed_agent(engine, 1)
    v1 = _seed_agent_version(engine, 1)
    # restricted_live accepted; active paper rejected.
    _insert_deployment(engine, agent_id=1, version_id=v1, mode="restricted_live")
    _seed_agent(engine, 2)
    v2 = _seed_agent_version(engine, 2)
    try:
        _insert_deployment(engine, agent_id=2, version_id=v2, mode="paper")
        raise AssertionError("A: an active paper deployment must be rejected")
    except Exception as exc:  # noqa: BLE001 - any IntegrityError-shaped failure
        if "must be rejected" in str(exc):
            raise
    print("  A fresh install: PASS")


def path_b_existing_live_rows(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", PRE_REVISION)
    _seed_agent(engine, 10)
    v = _seed_agent_version(engine, 10)
    binding_id = _seed_binding(engine, 10)
    dep_id = _insert_deployment(
        engine, agent_id=10, version_id=v, mode="restricted_live", status="running"
    )
    created = _scalar(engine, "SELECT created_at FROM agent_deployments WHERE id = :i", i=dep_id)
    _alembic(db_url, "upgrade", "head")
    row = _exec(
        engine,
        "SELECT agent_id, owner_address, mode, status, created_at, archived "
        "FROM agent_deployments WHERE id = :i",
        i=dep_id,
    ).one()
    assert row.agent_id == 10 and row.mode == "restricted_live", row
    assert row.status == "running" and row.created_at == created, row
    assert row.owner_address == "0x" + "b" * 40, row
    assert row.archived is False, row
    # Associated venue binding preserved unchanged.
    binding = _exec(
        engine, "SELECT agent_id, status FROM lighter_api_key_bindings WHERE id = :i", i=binding_id
    ).one()
    assert binding.agent_id == 10 and binding.status == "ACTIVE", binding
    print("  B existing live rows: PASS")


def path_c_legacy_paper_shadow(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", PRE_REVISION)
    _seed_agent(engine, 20)
    _seed_agent(engine, 21)
    v20 = _seed_agent_version(engine, 20)
    v21 = _seed_agent_version(engine, 21)
    paper_id = _insert_deployment(engine, agent_id=20, version_id=v20, mode="paper", status="running")
    shadow_id = _insert_deployment(engine, agent_id=21, version_id=v21, mode="shadow", status="running")
    bindings_before = _scalar(engine, "SELECT COUNT(*) FROM lighter_api_key_bindings")
    _alembic(db_url, "upgrade", "head")
    paper = _exec(
        engine, "SELECT mode, status, archived FROM agent_deployments WHERE id = :i", i=paper_id
    ).one()
    # Archived + disabled (moved out of 'running'); historical mode preserved.
    assert paper.archived is True and paper.mode == "paper", paper
    assert paper.status == "stopped", paper
    shadow = _exec(
        engine, "SELECT mode, status, archived FROM agent_deployments WHERE id = :i", i=shadow_id
    ).one()
    assert shadow.archived is True and shadow.mode == "shadow", shadow
    assert shadow.status == "stopped", shadow
    # No fabricated venue readiness: the migration created no bindings.
    bindings_after = _scalar(engine, "SELECT COUNT(*) FROM lighter_api_key_bindings")
    assert bindings_after == bindings_before, (bindings_before, bindings_after)
    _single_head(db_url)
    print("  C legacy paper/shadow archived: PASS")


def path_d_unknown_mode_aborts(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", PRE_REVISION)
    _seed_agent(engine, 30)
    v = _seed_agent_version(engine, 30)
    # The pre-revision ck_agent_deployment_mode CHECK forbids values outside
    # ('paper','shadow','live','restricted_live'); drop it to simulate a database
    # whose integrity escaped the constraint -- the scenario _abort_on_unknown
    # defends -- then prove the upgrade refuses to run and rolls back cleanly.
    _exec(engine, "ALTER TABLE agent_deployments DROP CONSTRAINT ck_agent_deployment_mode")
    _insert_deployment(engine, agent_id=30, version_id=v, mode="wat", status="running")
    result = _alembic(db_url, "upgrade", "head", expect_ok=False)
    assert result.returncode != 0, "D: an unknown mode must abort the upgrade"
    current = _alembic(db_url, "current")
    assert PRE_REVISION in current.stdout and NEW_REVISION not in current.stdout, current.stdout
    # No partial migration: the archived column (added first in upgrade()) must
    # have been rolled back, and the original row must be untouched.
    has_archived = _scalar(
        engine,
        "SELECT COUNT(*) FROM information_schema.columns "
        "WHERE table_name = 'agent_deployments' AND column_name = 'archived'",
    )
    assert has_archived == 0, "D: archived column must not persist (clean rollback)"
    row = _exec(
        engine, "SELECT mode, status FROM agent_deployments WHERE agent_id = 30"
    ).one()
    assert row.mode == "wat" and row.status == "running", row
    print("  D unknown mode fails safe + rolls back: PASS")


def path_e_downgrade_reupgrade(admin, db_url, engine) -> None:
    _alembic(db_url, "upgrade", "head")
    first = _check_clause(engine, "ck_agent_deployment_mode")
    _alembic(db_url, "downgrade", PRE_REVISION)
    assert "archived" not in _check_clause(engine, "ck_agent_deployment_mode")
    _alembic(db_url, "upgrade", "head")
    again = _check_clause(engine, "ck_agent_deployment_mode")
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
            db_name = f"purp_agentdeploy_{label.lower()}_{uuid.uuid4().hex[:8]}"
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
    print("agent_deployment_mode PG-16 matrix: ALL PATHS PASS")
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
            "matrix runs in CI where a PG service is available."
        )
        return 0
    try:
        _admin_engine(args.pg_dsn).connect().close()
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP: PostgreSQL server unreachable ({exc}); runs in CI.")
        return 0
    return run_matrix(args.pg_dsn)


if __name__ == "__main__":
    raise SystemExit(main())
