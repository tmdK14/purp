#!/usr/bin/env python3
"""Reproducible Alembic migration-integration harness (analysis only).

Purpose
-------
Reproduce, without touching any shared database, the two upgrade paths for
integrating a divergent Alembic lineage (e.g. Plan 6A's `live14privyauth01`) with
the canonical lineage on `main` (`privy0001`):

* **Path A — fresh install:** apply the combined graph to an empty database.
* **Path B — realistic upgrade:** bring an empty database to a realistic base
  revision (default `privy0001`), insert representative NON-SENSITIVE rows, then
  upgrade to the integrated head and verify the rows are preserved.

How it works
------------
1. Copies the given Alembic dir + ini to a temp location.
2. Merges in *extra* migration files (e.g. the Plan 6A `alembic/versions` from a
   worktree/artifact), **deduplicating by revision id** so the shared prefix is
   not duplicated.
3. Detects the two graph heads and writes a **temporary analytical merge
   revision** (`down_revision = (head_a, head_b)`, empty upgrade/downgrade).
4. Creates isolated databases (a throwaway PostgreSQL database per path when a
   `postgresql://` DSN is given; separate temp SQLite files with `--sqlite`),
   runs the two paths, inspects heads/tables, and drops/cleans them up.

Important caveats (printed at runtime)
--------------------------------------
* The temporary merge revision is **ANALYTICAL ONLY** — it is NOT the proposed
  production migration.
* Graph convergence (joining heads) does **NOT** resolve identity-model
  semantics (e.g. `privy_identities` vs `privy_auth_identities`); that is a
  separate reviewed migration (see docs/adr/0001-privy-identity-models.md).
* No `alembic stamp` is used anywhere.
* It never connects to a shared staging/production database — you pass the DSN.

Usage
-----
    # PostgreSQL 16 (isolated throwaway DBs on the given server; requires perms):
    python scripts/migration_integration_check.py \
        --pg-dsn postgresql://user:pass@host:5432/postgres \
        --extra-versions /path/to/plan6a/apps/api/alembic/versions

    # Portable self-test (no external DB), for CI:
    python scripts/migration_integration_check.py --sqlite \
        --extra-versions /path/to/plan6a/apps/api/alembic/versions
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_REV_RE = re.compile(r"^\s*revision\s*(?::\s*[^=]+)?=\s*['\"]([^'\"]+)['\"]", re.M)
_DOWN_RE = re.compile(r"^\s*down_revision\s*(?::\s*[^=]+)?=\s*(.+)$", re.M)


def _parse_meta(text: str) -> tuple[str | None, set[str]]:
    rev = _REV_RE.search(text)
    downs: set[str] = set()
    dm = _DOWN_RE.search(text)
    if dm:
        downs = set(re.findall(r"['\"]([^'\"]+)['\"]", dm.group(1)))
    return (rev.group(1) if rev else None), downs


def _collect_versions(dirs: list[Path]) -> dict[str, tuple[Path, str, set[str]]]:
    """Return {revision_id: (src_path, text, down_revisions)}; first occurrence wins."""
    out: dict[str, tuple[Path, str, set[str]]] = {}
    for d in dirs:
        for f in sorted(d.glob("*.py")):
            if f.name == "__init__.py":
                continue
            text = f.read_text(encoding="utf-8")
            rev, downs = _parse_meta(text)
            if rev and rev not in out:
                out[rev] = (f, text, downs)
    return out


def _heads(versions: dict[str, tuple[Path, str, set[str]]]) -> list[str]:
    referenced = set().union(*(downs for _, _, downs in versions.values())) if versions else set()
    return sorted(r for r in versions if r not in referenced)


def _run_alembic(work: Path, app_path: Path, db_url: str, *args: str) -> tuple[int, str]:
    env = dict(os.environ, PURP_DATABASE_URL=db_url, PYTHONPATH=str(app_path))
    r = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=str(work), env=env, capture_output=True, text=True,
    )
    full = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        print("ALEMBIC_FAIL", " ".join(args), full[-1600:], file=sys.stderr)
    outlines = full.splitlines()
    return r.returncode, (outlines[-1] if outlines else "")


def build_integrated(work: Path, alembic_dir: Path, alembic_ini: Path, extra_versions: list[Path]) -> tuple[str, list[str]]:
    shutil.copytree(alembic_dir, work / "alembic")
    shutil.copy(alembic_ini, work / "alembic.ini")
    # force script_location to the copied dir (absolute; forward slashes so the
    # regex replacement string never contains backslash escapes)
    ini = (work / "alembic.ini").read_text(encoding="utf-8")
    _script_loc = str(work / "alembic").replace("\\", "/")
    ini = re.sub(r"(?m)^script_location\s*=.*$", lambda _m: f"script_location = {_script_loc}", ini)
    (work / "alembic.ini").write_text(ini, encoding="utf-8")

    vdir = work / "alembic" / "versions"
    base = _collect_versions([vdir])
    merged = _collect_versions([vdir] + extra_versions)
    # write extra-only files into the versions dir
    added = 0
    for rev, (src, text, _downs) in merged.items():
        if rev not in base:
            (vdir / f"_extra_{rev}.py").write_text(text, encoding="utf-8")
            added += 1
    all_versions = _collect_versions([vdir])
    heads = _heads(all_versions)
    if len(heads) != 2:
        return "", heads  # caller reports
    merge_src = (
        "from __future__ import annotations\n"
        'revision = "intg_merge_analysis"\n'
        f'down_revision = ({heads[0]!r}, {heads[1]!r})\n'
        "branch_labels = None\ndepends_on = None\n"
        "def upgrade():\n    pass\n"
        "def downgrade():\n    pass\n"
    )
    (vdir / "_intg_merge_analysis.py").write_text(merge_src, encoding="utf-8")
    return "intg_merge_analysis", heads


def _pg_admin(dsn: str):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    u = make_url(dsn).set(drivername="postgresql+psycopg")
    return u, create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Alembic migration-integration analysis harness")
    ap.add_argument("--extra-versions", required=True, help="dir of Plan 6A migration files to merge")
    ap.add_argument("--alembic-dir", default=None, help="source alembic dir (default: <repo>/apps/api/alembic)")
    ap.add_argument("--alembic-ini", default=None, help="source alembic.ini (default: <repo>/apps/api/alembic.ini)")
    ap.add_argument("--app-path", default=None, help="dir to put on PYTHONPATH (default: <repo>/apps/api)")
    ap.add_argument("--pg-dsn", default=None, help="postgres base DSN (…/postgres); isolated DBs are created+dropped")
    ap.add_argument("--sqlite", action="store_true", help="portable self-test using temp sqlite files (no external DB)")
    ap.add_argument("--base-rev", default="privy0001", help="realistic upgrade base revision (Path B)")
    ap.add_argument("--seed-table", default="privy_identities")
    ap.add_argument("--seed-sql", default=(
        "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
        "values ('did:privy:existing','0x' || replace(hex(zeroblob(20)),'00','aa'), datetime('now'), datetime('now'), datetime('now'))"
    ), help="SQL to seed a representative row after reaching --base-rev")
    ap.add_argument("--seed-sql-pg", default=(
        "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
        "values ('did:privy:existing','0x'||repeat('a',40), now(), now(), now())"
    ))
    ap.add_argument("--keep", action="store_true", help="do not drop isolated DBs (debug)")
    args = ap.parse_args(argv[1:])

    repo = Path(__file__).resolve().parents[1]
    alembic_dir = Path(args.alembic_dir) if args.alembic_dir else repo / "apps" / "api" / "alembic"
    alembic_ini = Path(args.alembic_ini) if args.alembic_ini else repo / "apps" / "api" / "alembic.ini"
    app_path = Path(args.app_path) if args.app_path else repo / "apps" / "api"
    extra = [Path(args.extra_versions)]
    for p in [alembic_dir, alembic_ini, app_path, extra[0]]:
        if not p.exists():
            print(f"ERROR: path not found: {p}", file=sys.stderr)
            return 2
    if not args.sqlite and not args.pg_dsn:
        print("ERROR: provide --pg-dsn (postgres) or --sqlite (portable self-test)", file=sys.stderr)
        return 2

    print("=== migration-integration harness (ANALYSIS ONLY) ===")
    print("NOTE: the merge revision is analytical only; NOT the production migration.")
    print("NOTE: graph convergence does NOT resolve identity-model semantics (see ADR-0001).")
    print("NOTE: no `alembic stamp` is used; isolated databases are dropped afterward.\n")

    from sqlalchemy import create_engine, text

    tmp = Path(tempfile.mkdtemp(prefix="mig_intg_"))
    dbs_to_drop: list[str] = []
    pg_admin = None
    try:
        head, heads = build_integrated(tmp, alembic_dir, alembic_ini, extra)
        print(f"graph heads before merge: {heads}")
        if not head:
            print("ERROR: expected exactly two heads to merge; got", heads, file=sys.stderr)
            return 1

        if args.sqlite:
            def new_db(name: str) -> str:
                path = tmp / f"{name}.sqlite"
                if path.exists():
                    path.unlink()
                return f"sqlite:///{path}"
            engine_for = lambda url: create_engine(url)
            seed_sql = args.seed_sql
        else:
            u, pg_admin = _pg_admin(args.pg_dsn)
            def new_db(name: str) -> str:
                with pg_admin.connect() as c:
                    c.execute(text(f"DROP DATABASE IF EXISTS {name}"))
                    c.execute(text(f"CREATE DATABASE {name}"))
                dbs_to_drop.append(name)
                from sqlalchemy.engine import make_url
                return make_url(u).set(database=name).render_as_string(hide_password=False)
            engine_for = lambda url: create_engine(url)
            seed_sql = args.seed_sql_pg

        # ---- Path A: fresh install ----
        a_url = new_db("mig_intg_a")
        rc, last = _run_alembic(tmp, app_path, a_url, "upgrade", "head")
        ea = engine_for(a_url)
        with ea.connect() as c:
            hrows = c.execute(text("select count(*) from alembic_version")).scalar()
            def has(t):
                if args.sqlite:
                    return bool(c.execute(text("select name from sqlite_master where type='table' and name=:t"), {"t": t}).first())
                return bool(c.execute(text("select to_regclass(:t)"), {"t": t}).scalar())
            print(f"PATH_A upgrade rc={rc} :: heads_rows={hrows} "
                  f"privy_identities={has('privy_identities')} privy_auth_identities={has('privy_auth_identities')} "
                  f"lighter_api_key_bindings={has('lighter_api_key_bindings')}")
        ea.dispose()

        # ---- Path B: realistic base + seed + upgrade ----
        b_url = new_db("mig_intg_b")
        rc1, last1 = _run_alembic(tmp, app_path, b_url, "upgrade", args.base_rev)
        eb = engine_for(b_url)
        with eb.connect() as c:
            c.execute(text(seed_sql))
            c.commit()  # SQLAlchemy 2.0 requires explicit commit (both dialects)
            before = c.execute(text(f"select count(*) from {args.seed_table}")).scalar()
        eb.dispose()
        rc2, last2 = _run_alembic(tmp, app_path, b_url, "upgrade", "head")
        eb = engine_for(b_url)
        with eb.connect() as c:
            after = c.execute(text(f"select count(*) from {args.seed_table}")).scalar()
            preserved = c.execute(text(f"select privy_user_id from {args.seed_table} limit 1")).scalar()
            hrows = c.execute(text("select count(*) from alembic_version")).scalar()
            def has2(t):
                if args.sqlite:
                    return bool(c.execute(text("select name from sqlite_master where type='table' and name=:t"), {"t": t}).first())
                return bool(c.execute(text("select to_regclass(:t)"), {"t": t}).scalar())
            print(f"PATH_B base({args.base_rev}) rc={rc1} -> head rc={rc2} :: "
                  f"{args.seed_table}_before={before} after={after} preserved_row={preserved!r} "
                  f"privy_auth_identities={has2('privy_auth_identities')} heads_rows={hrows}")
        eb.dispose()

        ok = (rc == 0 and rc1 == 0 and rc2 == 0 and before == after == 1 and hrows == 1)
        print("\nRESULT:", "PASS" if ok else "CHECK", "(single integrated head; existing rows preserved; additive)")
        return 0 if ok else 1
    finally:
        if pg_admin is not None and not args.keep:
            with pg_admin.connect() as c:
                for n in dbs_to_drop:
                    c.execute(text(f"DROP DATABASE IF EXISTS {n}"))
            print("dropped isolated databases:", dbs_to_drop)
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))
