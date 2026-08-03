#!/usr/bin/env python3
"""Stack 1 PostgreSQL 16 migration matrix (identity canonical + backfill).

Runs against isolated throwaway PostgreSQL databases (created + dropped; never a
shared environment). Exercises the Stack 1 identity migrations (`s1identcanon01`,
`s1identbackfill01`) on real PostgreSQL:

* Path A — fresh install: empty DB -> full graph -> one head, canonical table +
  constraints/indexes, `alembic check` clean.
* Path B — realistic main upgrade: -> privy0001, seed valid legacy rows, ->
  head, verify preserved + mapped + normalized + environment=production + head.
* Path C — conflicts (separate DBs): malformed wallet, mixed-case duplicate,
  pre-existing canonical conflict -> `upgrade head` must FAIL and roll back.
* Path D — rollback: -> head, -> downgrade privy0001 (legacy retained), ->
  re-upgrade (deterministic).
* Concurrency: two sessions insert the same (environment, privy_user_id) -> the
  unique constraint permits exactly one.

No `alembic stamp`, no shared DB. Usage:
    python scripts/stack1_pg_matrix.py --pg-dsn postgresql://user:pass@host:5432/postgres
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_API = _REPO / "apps" / "api"


def _alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PURP_DATABASE_URL=db_url)
    r = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
                       cwd=str(_API), env=env, capture_output=True, text=True)
    if r.returncode != 0:
        print("ALEMBIC_FAIL", " ".join(args), (r.stdout + r.stderr)[-1500:], file=sys.stderr)
    return r


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pg-dsn", required=True)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv[1:])

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    u = make_url(args.pg_dsn).set(drivername="postgresql+psycopg")
    admin = create_engine(u.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        print("PG_VERSION", c.execute(text("show server_version")).scalar())

    created: list[str] = []
    failures: list[str] = []

    def new_db(name: str) -> str:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            c.execute(text(f"CREATE DATABASE {name}"))
        created.append(name)
        return make_url(u).set(database=name).render_as_string(hide_password=False)

    def eng(url: str):
        return create_engine(url, isolation_level="AUTOCOMMIT")

    def seed_legacy(url: str, rows):
        with eng(url).connect() as c:
            for did, w in rows:
                c.execute(text(
                    "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
                    "values (:d,:w, now(), now(), now())"), {"d": did, "w": w})

    def check(name: str, cond: bool, detail: str = ""):
        print(("PASS " if cond else "FAIL ") + name + ((" :: " + detail) if detail else ""))
        if not cond:
            failures.append(name)

    try:
        # ---------- Path A ----------
        a = new_db("s1_a")
        rA = _alembic(a, "upgrade", "head"); rcA = rA.returncode
        if rcA != 0:
            print("PathA upgrade failed:", (rA.stdout + rA.stderr)[-1500:])
        chk = _alembic(a, "check")
        with eng(a).connect() as c:
            heads = c.execute(text("select count(*) from alembic_version")).scalar()
            has = bool(c.execute(text("select to_regclass('privy_auth_identities')")).scalar())
            cons = [r[0] for r in c.execute(text(
                "select conname from pg_constraint where conrelid='privy_auth_identities'::regclass")).all()]
            idx = [r[0] for r in c.execute(text(
                "select indexname from pg_indexes where tablename='privy_auth_identities'")).all()]
        check("PathA fresh-install rc=0", rcA == 0)
        check("PathA single head", heads == 1)
        check("PathA canonical table + constraints",
              has and "uq_privy_auth_identity_env_did" in cons and "uq_privy_auth_identity_env_wallet" in cons
              and "ck_privy_auth_identity_wallet_format" in cons and "ck_privy_auth_identity_environment" in cons,
              f"cons={sorted(cons)}")
        check("PathA indexes present", any("environment" in i for i in idx) and any("wallet" in i for i in idx))
        check("PathA alembic check clean", chk.returncode == 0 and "No new upgrade operations detected" in (chk.stdout + chk.stderr))

        # ---------- Path B ----------
        b = new_db("s1_b")
        _alembic(b, "upgrade", "privy0001")
        seed_legacy(b, [("did:privy:a", "0x" + "aa" * 20), ("did:privy:b", "0x" + "bb" * 20)])
        rcB = _alembic(b, "upgrade", "head").returncode
        with eng(b).connect() as c:
            rows = {(r[0], r[1], r[2]) for r in c.execute(text(
                "select privy_user_id, primary_wallet_address, environment from privy_auth_identities")).all()}
            bheads = c.execute(text("select count(*) from alembic_version")).scalar()
        check("PathB rc=0 + single head", rcB == 0 and bheads == 1)
        check("PathB rows preserved+mapped+normalized+production", rows == {
            ("did:privy:a", "0x" + "aa" * 20, "production"),
            ("did:privy:b", "0x" + "bb" * 20, "production")}, str(rows))

        # ---------- Path C ----------
        for name, rows, seed_canon, expect_word in [
            ("malformed", [("did:privy:a", "0xshort")], None, "malformed"),
            ("mixedcase-dup", [("did:privy:a", "0x" + "Ab" * 20), ("did:privy:b", "0x" + "aB" * 20)], None, "collision"),
            ("preexisting-conflict", [("did:privy:a", "0x" + "aa" * 20)],
             ("production", "did:privy:a", "0x" + "cc" * 20), "conflict"),
        ]:
            cdb = new_db(f"s1_c_{name.replace('-', '_')}")
            target = "s1identcanon01" if seed_canon else "privy0001"
            _alembic(cdb, "upgrade", target)
            if seed_canon:
                env_, did_, w_ = seed_canon
                with eng(cdb).connect() as c:
                    c.execute(text(
                        "insert into privy_auth_identities (environment,privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
                        "values (:e,:d,:w, now(), now(), now())"), {"e": env_, "d": did_, "w": w_})
            seed_legacy(cdb, rows)
            r = _alembic(cdb, "upgrade", "head")
            with eng(cdb).connect() as c:
                # backfilled (non pre-seed) canonical rows must be zero (rolled back)
                canon = c.execute(text("select count(*) from privy_auth_identities")).scalar()
            aborted = r.returncode != 0 and expect_word in (r.stdout + r.stderr).lower()
            expected_canon = 1 if seed_canon else 0
            check(f"PathC {name} aborts safely", aborted and canon == expected_canon, f"rc={r.returncode} canon={canon}")

        # ---------- Path D ----------
        d = new_db("s1_d")
        _alembic(d, "upgrade", "privy0001")
        seed_legacy(d, [("did:privy:a", "0x" + "aa" * 20)])
        _alembic(d, "upgrade", "head")
        rcDown = _alembic(d, "downgrade", "privy0001").returncode
        with eng(d).connect() as c:
            legacy = c.execute(text("select count(*) from privy_identities")).scalar()
            has_canon = bool(c.execute(text("select to_regclass('privy_auth_identities')")).scalar())
        rcRe = _alembic(d, "upgrade", "head").returncode
        with eng(d).connect() as c:
            canon2 = c.execute(text("select count(*) from privy_auth_identities where environment='production'")).scalar()
        check("PathD downgrade keeps legacy + drops canonical", rcDown == 0 and legacy == 1 and not has_canon)
        check("PathD re-upgrade deterministic", rcRe == 0 and canon2 == 1)

        # ---------- Concurrency ----------
        cc = new_db("s1_cc")
        _alembic(cc, "upgrade", "head")
        e2 = create_engine(cc if False else make_url(cc).set(drivername="postgresql+psycopg"))
        c1 = e2.connect(); c2 = e2.connect()
        try:
            t1 = c1.begin(); t2 = c2.begin()
            ins = ("insert into privy_auth_identities (environment,privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
                   "values ('production','did:dup','0x'||repeat('d',40), now(), now(), now())")
            c1.execute(text(ins)); t1.commit()
            ok2 = True
            try:
                c2.execute(text(ins)); t2.commit()
            except Exception:
                ok2 = False; t2.rollback()
            with eng(cc).connect() as c:
                n = c.execute(text("select count(*) from privy_auth_identities where privy_user_id='did:dup'")).scalar()
            check("Concurrency: exactly one same-(env,did) insert wins", n == 1 and not ok2, f"rows={n} second_ok={ok2}")
        finally:
            c1.close(); c2.close(); e2.dispose()

        print("\nSTACK1_PG_MATRIX", "PASS" if not failures else f"FAIL ({failures})")
        return 0 if not failures else 1
    finally:
        if not args.keep:
            with admin.connect() as c:
                for n in created:
                    c.execute(text(f"DROP DATABASE IF EXISTS {n} WITH (FORCE)"))
            print("cleanup: dropped", created)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))
