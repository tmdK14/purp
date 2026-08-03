#!/usr/bin/env python3
"""Reproducible Alembic migration-integration harness (analysis only).

Reproduces, WITHOUT touching any shared database, the two upgrade paths for
integrating a divergent Plan 6A lineage (`live14privyauth01`) with the canonical
`main` lineage (`privy0001`):

* **Path A — fresh install:** apply the combined graph to an empty database.
* **Path B — realistic upgrade:** bring an empty database to a realistic base
  revision (default `privy0001`), insert representative NON-SENSITIVE rows, then
  upgrade to the integrated head and verify the rows are preserved.

A reviewer runs ONE documented command from a clean checkout (see
docs/integration/plan6a-migration-integration-harness.md), pointing at a `main`
worktree and a Plan 6A worktree. The harness validates all supplied paths and
prints: main SHA, Plan 6A SHA, migration dirs, app path, PostgreSQL version,
starting heads, analytical merge head, resulting tables, row-preservation, and
cleanup — so it never silently relies on the developer's workspace layout.

Caveats (also printed at runtime):
* the merge revision is **ANALYTICAL ONLY** — NOT the proposed production
  migration; graph convergence does NOT resolve identity-model semantics
  (see docs/adr/0001-privy-identity-models.md);
* no `alembic stamp` is used; isolated databases are dropped afterward;
* it never connects to a shared staging/production database — you pass the DSN.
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


class HarnessError(Exception):
    """Raised for validation / graph problems (missing paths, dup revisions,
    unexpected head count) so callers and tests get a clear, typed failure."""


# --------------------------------------------------------------------------- #
# pure helpers (unit-tested without a database)
# --------------------------------------------------------------------------- #
def git_head(worktree: Path) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(worktree), "rev-parse", "HEAD"],
                           capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    except OSError:
        return None


def validate_dir(path: Path, label: str) -> Path:
    if not path.exists() or not path.is_dir():
        raise HarnessError(f"{label} not found or not a directory: {path}")
    return path


def validate_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise HarnessError(f"{label} not found: {path}")
    return path


def parse_meta(text: str) -> tuple[str | None, set[str]]:
    rev = _REV_RE.search(text)
    downs: set[str] = set()
    dm = _DOWN_RE.search(text)
    if dm:
        downs = set(re.findall(r"['\"]([^'\"]+)['\"]", dm.group(1)))
    return (rev.group(1) if rev else None), downs


def collect_versions(dirs: list[Path]) -> dict[str, tuple[Path, str, set[str]]]:
    """{revision_id: (src_path, text, down_revisions)}; first occurrence wins
    (so a shared-prefix revision present in both dirs is de-duplicated)."""
    out: dict[str, tuple[Path, str, set[str]]] = {}
    for d in dirs:
        for f in sorted(d.glob("*.py")):
            if f.name == "__init__.py":
                continue
            text = f.read_text(encoding="utf-8")
            rev, downs = parse_meta(text)
            if rev and rev not in out:
                out[rev] = (f, text, downs)
    return out


def find_duplicate_revisions(version_dir: Path) -> dict[str, list[str]]:
    """Return {revision_id: [filenames]} for any revision id claimed by more than
    one file in a single directory (alembic rejects this)."""
    seen: dict[str, list[str]] = {}
    for f in sorted(version_dir.glob("*.py")):
        if f.name == "__init__.py":
            continue
        rev, _ = parse_meta(f.read_text(encoding="utf-8"))
        if rev:
            seen.setdefault(rev, []).append(f.name)
    return {r: fs for r, fs in seen.items() if len(fs) > 1}


def graph_heads(versions: dict[str, tuple[Path, str, set[str]]]) -> list[str]:
    referenced = set().union(*(downs for _, _, downs in versions.values())) if versions else set()
    return sorted(r for r in versions if r not in referenced)


# --------------------------------------------------------------------------- #
# integration build
# --------------------------------------------------------------------------- #
def build_integrated(work: Path, alembic_dir: Path, alembic_ini: Path, extra_versions: list[Path]) -> tuple[str, list[str]]:
    shutil.copytree(alembic_dir, work / "alembic")
    shutil.copy(alembic_ini, work / "alembic.ini")
    ini = (work / "alembic.ini").read_text(encoding="utf-8")
    _loc = str(work / "alembic").replace("\\", "/")
    ini = re.sub(r"(?m)^script_location\s*=.*$", lambda _m: f"script_location = {_loc}", ini)
    (work / "alembic.ini").write_text(ini, encoding="utf-8")

    vdir = work / "alembic" / "versions"
    base = collect_versions([vdir])
    merged = collect_versions([vdir] + extra_versions)
    for rev, (src, text, _downs) in merged.items():
        if rev not in base:
            (vdir / f"_extra_{rev}.py").write_text(text, encoding="utf-8")

    dups = find_duplicate_revisions(vdir)
    if dups:
        raise HarnessError(f"duplicate revision identifiers after merge: {dups}")

    all_versions = collect_versions([vdir])
    heads = graph_heads(all_versions)
    if len(heads) != 2:
        raise HarnessError(f"expected exactly two graph heads to merge, got {len(heads)}: {heads}")

    merge_src = (
        "from __future__ import annotations\n"
        'revision = "intg_merge_analysis"\n'
        f"down_revision = ({heads[0]!r}, {heads[1]!r})\n"
        "branch_labels = None\ndepends_on = None\n"
        "def upgrade():\n    pass\n"
        "def downgrade():\n    pass\n"
    )
    (vdir / "_intg_merge_analysis.py").write_text(merge_src, encoding="utf-8")
    return "intg_merge_analysis", heads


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


# --------------------------------------------------------------------------- #
# input resolution
# --------------------------------------------------------------------------- #
class Inputs:
    def __init__(self, alembic_dir, alembic_ini, app_path, extra_versions, main_sha, plan6a_sha):
        self.alembic_dir = alembic_dir
        self.alembic_ini = alembic_ini
        self.app_path = app_path
        self.extra_versions = extra_versions
        self.main_sha = main_sha
        self.plan6a_sha = plan6a_sha


def resolve_inputs(args) -> Inputs:
    if args.main_worktree:
        mw = validate_dir(Path(args.main_worktree).resolve(), "--main-worktree")
        alembic_dir = validate_dir(mw / "apps" / "api" / "alembic", "main alembic dir")
        alembic_ini = validate_file(mw / "apps" / "api" / "alembic.ini", "main alembic.ini")
        main_sha = git_head(mw)
    elif args.main_alembic:
        alembic_dir = validate_dir(Path(args.main_alembic).resolve(), "--main-alembic")
        alembic_ini = validate_file(Path(args.main_alembic_ini).resolve(), "--main-alembic-ini") if args.main_alembic_ini else validate_file(alembic_dir.parent / "alembic.ini", "alembic.ini")
        main_sha = None
    else:
        raise HarnessError("provide --main-worktree OR --main-alembic")

    if args.plan6a_worktree:
        pw = validate_dir(Path(args.plan6a_worktree).resolve(), "--plan6a-worktree")
        extra_versions = [validate_dir(pw / "apps" / "api" / "alembic" / "versions", "plan6a versions dir")]
        app_path = validate_dir(pw / "apps" / "api", "plan6a app path")
        plan6a_sha = git_head(pw)
    elif args.extra_versions and args.app_path:
        extra_versions = [validate_dir(Path(args.extra_versions).resolve(), "--extra-versions")]
        app_path = validate_dir(Path(args.app_path).resolve(), "--app-path")
        plan6a_sha = None
    else:
        raise HarnessError("provide --plan6a-worktree OR both --extra-versions and --app-path")

    return Inputs(alembic_dir, alembic_ini, app_path, extra_versions, main_sha, plan6a_sha)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Alembic migration-integration analysis harness (analysis only)")
    ap.add_argument("--main-worktree", help="a main checkout (derives apps/api/alembic + alembic.ini)")
    ap.add_argument("--plan6a-worktree", help="a Plan 6A checkout (derives versions dir + app path)")
    ap.add_argument("--main-alembic", help="explicit main alembic dir (instead of --main-worktree)")
    ap.add_argument("--main-alembic-ini", help="explicit main alembic.ini")
    ap.add_argument("--extra-versions", help="explicit Plan 6A versions dir (with --app-path)")
    ap.add_argument("--app-path", help="explicit dir for PYTHONPATH (Plan 6A app; migrations import app.*)")
    ap.add_argument("--pg-dsn", help="postgres base DSN (…/postgres); isolated DBs are created+dropped")
    ap.add_argument("--sqlite", action="store_true", help="portable self-test using temp sqlite files")
    ap.add_argument("--base-rev", default="privy0001", help="realistic upgrade base revision (Path B)")
    ap.add_argument("--seed-table", default="privy_identities")
    ap.add_argument("--keep", action="store_true", help="do not drop isolated DBs / temp dir (debug)")
    return ap


_SEED_SQLITE = (
    "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
    "values ('did:privy:existing','0x' || replace(hex(zeroblob(20)),'00','aa'), datetime('now'), datetime('now'), datetime('now'))"
)
_SEED_PG = (
    "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
    "values ('did:privy:existing','0x'||repeat('a',40), now(), now(), now())"
)


def main(argv: list[str]) -> int:
    args = build_arg_parser().parse_args(argv[1:])
    if not args.sqlite and not args.pg_dsn:
        print("ERROR: provide --pg-dsn (postgres) or --sqlite (portable self-test)", file=sys.stderr)
        return 2
    try:
        inp = resolve_inputs(args)
    except HarnessError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    print("=== migration-integration harness (ANALYSIS ONLY) ===")
    print("NOTE: the merge revision is analytical only; NOT the production migration.")
    print("NOTE: graph convergence does NOT resolve identity-model semantics (see ADR-0001).")
    print("NOTE: no `alembic stamp` is used; isolated databases are dropped afterward.")
    print(f"main_sha       = {inp.main_sha}")
    print(f"plan6a_sha     = {inp.plan6a_sha}")
    print(f"main_alembic   = {inp.alembic_dir}")
    print(f"plan6a_versions= {inp.extra_versions[0]}")
    print(f"app_path       = {inp.app_path}")

    tmp = Path(tempfile.mkdtemp(prefix="mig_intg_"))
    dbs_to_drop: list[str] = []
    pg_admin = None
    cleanup_ok = True
    try:
        head, heads = build_integrated(tmp, inp.alembic_dir, inp.alembic_ini, inp.extra_versions)
        print(f"starting_heads = {heads}")
        print(f"merge_head     = {head}")

        if args.sqlite:
            import sqlite3
            print(f"db_engine      = sqlite {sqlite3.sqlite_version}")

            def new_db(name: str) -> str:
                p = tmp / f"{name}.sqlite"
                if p.exists():
                    p.unlink()
                return f"sqlite:///{p}"

            seed_sql = _SEED_SQLITE

            def regclass(c, t):
                return bool(c.execute(text("select name from sqlite_master where type='table' and name=:t"), {"t": t}).first())
        else:
            u = make_url(args.pg_dsn).set(drivername="postgresql+psycopg")
            pg_admin = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
            with pg_admin.connect() as c:
                print(f"db_engine      = postgresql {c.execute(text('show server_version')).scalar()}")

            def new_db(name: str) -> str:
                with pg_admin.connect() as c:
                    c.execute(text(f"DROP DATABASE IF EXISTS {name}"))
                    c.execute(text(f"CREATE DATABASE {name}"))
                dbs_to_drop.append(name)
                return make_url(u).set(database=name).render_as_string(hide_password=False)

            seed_sql = _SEED_PG

            def regclass(c, t):
                return bool(c.execute(text("select to_regclass(:t)"), {"t": t}).scalar())

        def engine_for(url: str):
            return create_engine(url if args.sqlite else make_url(url).set(drivername="postgresql+psycopg"))

        # ---- Path A: fresh install ----
        a = new_db("mig_intg_a")
        rc_a, _ = _run_alembic(tmp, inp.app_path, a, "upgrade", "head")
        ea = engine_for(a)
        with ea.connect() as c:
            a_heads = c.execute(text("select count(*) from alembic_version")).scalar()
            a_tables = c.execute(text(
                "select count(*) from sqlite_master where type='table'" if args.sqlite
                else "select count(*) from information_schema.tables where table_schema='public'"
            )).scalar()
            a_pi, a_pai, a_lb = regclass(c, "privy_identities"), regclass(c, "privy_auth_identities"), regclass(c, "lighter_api_key_bindings")
        ea.dispose()
        print(f"PATH_A rc={rc_a} heads_rows={a_heads} tables={a_tables} "
              f"privy_identities={a_pi} privy_auth_identities={a_pai} lighter_api_key_bindings={a_lb}")

        # ---- Path B: realistic base + seed + upgrade ----
        b = new_db("mig_intg_b")
        rc_b0, _ = _run_alembic(tmp, inp.app_path, b, "upgrade", args.base_rev)
        eb = engine_for(b)
        with eb.connect() as c:
            c.execute(text(seed_sql))
            c.commit()
            before = c.execute(text(f"select count(*) from {args.seed_table}")).scalar()
        eb.dispose()
        rc_b1, _ = _run_alembic(tmp, inp.app_path, b, "upgrade", "head")
        eb = engine_for(b)
        with eb.connect() as c:
            after = c.execute(text(f"select count(*) from {args.seed_table}")).scalar()
            preserved = c.execute(text(f"select privy_user_id from {args.seed_table} limit 1")).scalar()
            b_heads = c.execute(text("select count(*) from alembic_version")).scalar()
            b_pai = regclass(c, "privy_auth_identities")
            b_lb = regclass(c, "lighter_api_key_bindings")
        eb.dispose()
        print(f"PATH_B base({args.base_rev}) rc={rc_b0} -> head rc={rc_b1} "
              f"{args.seed_table}_before={before} after={after} preserved={preserved!r} "
              f"privy_auth_identities={b_pai} lighter_api_key_bindings={b_lb} heads_rows={b_heads}")

        ok = (rc_a == 0 and rc_b0 == 0 and rc_b1 == 0 and before == after == 1
              and a_heads == 1 and b_heads == 1 and a_pi and a_pai and b_pai)
        print("RESULT:", "PASS" if ok else "FAIL", "(single integrated head; existing rows preserved; additive)")
        return 0 if ok else 1
    except HarnessError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if pg_admin is not None and not args.keep:
            try:
                with pg_admin.connect() as c:
                    for n in dbs_to_drop:
                        c.execute(text(f"DROP DATABASE IF EXISTS {n}"))
                print("cleanup: dropped isolated databases:", dbs_to_drop)
            except Exception as exc:  # noqa: BLE001
                cleanup_ok = False
                print(f"cleanup: FAILED to drop databases {dbs_to_drop}: {exc}", file=sys.stderr)
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
        if not cleanup_ok:
            print("cleanup: incomplete (see above)", file=sys.stderr)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))
