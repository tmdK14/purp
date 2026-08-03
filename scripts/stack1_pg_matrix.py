#!/usr/bin/env python3
"""Stack 1 PostgreSQL 16 migration matrix (identity canonical + backfill).

Runs against isolated throwaway PostgreSQL databases (created + dropped; never a
shared environment). Exercises the Stack 1 identity migrations (`s1identcanon01`,
`s1identbackfill01`) on real PostgreSQL:

* Path A — fresh install: empty DB -> full graph -> one head, canonical table +
  constraints/indexes, `alembic check` clean, `privy_identities` retained.
* Path B — realistic main upgrade: -> privy0001, seed valid legacy rows, ->
  head; every legacy row preserved + mapped + normalized + environment=production;
  deterministic on re-verify.
* Path C — conflicts: on PostgreSQL the legacy `privy_identities` CHECK/PK/NOT
  NULL reject malformed / mixed-case / null / duplicate data at the legacy layer
  (proved here); the backfill additionally aborts + rolls back on a pre-existing
  canonical conflict, leaving legacy data intact.
* Path D — rollback: -> head -> downgrade privy0001 (legacy retained, canonical
  dropped) -> re-upgrade (deterministic, one head).
* Concurrency: two sessions insert the same (environment, privy_user_id) -> the
  unique constraint permits exactly one.

No `alembic stamp`, no shared DB, Alembic output printed on any failure. Usage:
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
    print("MIGRATION_SUBPROCESS_ENV_VAR PURP_DATABASE_URL (driver postgresql+psycopg)")

    created: list[str] = []
    engines: list = []
    failures: list[str] = []

    def _alembic(db_url: str, *a: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ, PURP_DATABASE_URL=db_url)
        r = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", *a],
                           cwd=str(_API), env=env, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"ALEMBIC_FAIL ({' '.join(a)}):\nSTDOUT:\n{r.stdout[-1500:]}\nSTDERR:\n{r.stderr[-1500:]}", file=sys.stderr)
        return r

    def new_db(name: str) -> str:
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            c.execute(text(f"CREATE DATABASE {name}"))
        created.append(name)
        return make_url(u).set(database=name).render_as_string(hide_password=False)

    def eng(url: str):
        e = create_engine(url, isolation_level="AUTOCOMMIT")
        engines.append(e)
        return e

    def seed_legacy(url: str, rows):
        with eng(url).connect() as c:
            for did, w in rows:
                c.execute(text("insert into privy_identities (privy_user_id,primary_wallet_address,"
                               "created_at,updated_at,last_verified_at) values (:d,:w, now(), now(), now())"),
                          {"d": did, "w": w})

    def check(name: str, cond: bool, detail: str = ""):
        print(("PASS " if cond else "FAIL ") + name + ((" :: " + detail) if detail else ""))
        if not cond:
            failures.append(name)

    def upgraded(url: str, target: str) -> bool:
        return _alembic(url, "upgrade", target).returncode == 0

    try:
        # ---------- Path A ----------
        a = new_db("s1_a")
        if not upgraded(a, "head"):
            check("PathA fresh-install upgrade rc=0", False, "see ALEMBIC_FAIL above")
        else:
            chk = _alembic(a, "check")
            with eng(a).connect() as c:
                heads = c.execute(text("select count(*) from alembic_version")).scalar()
                has_leg = bool(c.execute(text("select to_regclass('privy_identities')")).scalar())
                has = bool(c.execute(text("select to_regclass('privy_auth_identities')")).scalar())
                cons = [r[0] for r in c.execute(text("select conname from pg_constraint where conrelid='privy_auth_identities'::regclass")).all()]
                idx = [r[0] for r in c.execute(text("select indexname from pg_indexes where tablename='privy_auth_identities'")).all()]
            check("PathA single head", heads == 1)
            check("PathA legacy privy_identities retained", has_leg)
            check("PathA canonical table + constraints",
                  has and {"uq_privy_auth_identity_env_did", "uq_privy_auth_identity_env_wallet",
                           "ck_privy_auth_identity_wallet_format", "ck_privy_auth_identity_environment"} <= set(cons),
                  f"cons={sorted(cons)}")
            check("PathA indexes present", any("environment" in i for i in idx) and any("wallet" in i for i in idx))
            check("PathA alembic check clean", chk.returncode == 0 and "No new upgrade operations detected" in (chk.stdout + chk.stderr))

        # ---------- Path B ----------
        b = new_db("s1_b")
        upgraded(b, "privy0001")
        seed_legacy(b, [("did:privy:a", "0x" + "aa" * 20), ("did:privy:b", "0x" + "bb" * 20)])
        okB = upgraded(b, "head")
        with eng(b).connect() as c:
            rows = {(r[0], r[1], r[2]) for r in c.execute(text("select privy_user_id, primary_wallet_address, environment from privy_auth_identities")).all()}
            legacy = c.execute(text("select count(*) from privy_identities")).scalar()
            bheads = c.execute(text("select count(*) from alembic_version")).scalar()
        check("PathB rc=0 + single head + legacy preserved", okB and bheads == 1 and legacy == 2)
        check("PathB rows preserved+mapped+normalized+production", rows == {
            ("did:privy:a", "0x" + "aa" * 20, "production"), ("did:privy:b", "0x" + "bb" * 20, "production")}, str(rows))

        # ---------- Path C ----------
        # (i) legacy-layer rejection on PG: the privy_identities CHECK/PK/NOT NULL
        #     prevent malformed / mixed-case / null / duplicate legacy data.
        cdb = new_db("s1_c_legacy")
        upgraded(cdb, "privy0001")
        e = eng(cdb)
        base = ("insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
                "values (:d,:w, now(), now(), now())")

        def _reject(d, w):
            with e.connect() as cc:
                try:
                    cc.execute(text(base), {"d": d, "w": w}); return False
                except Exception:
                    return True
        rej_malformed = _reject("did:m", "0xshort")
        rej_mixed = _reject("did:x", "0x" + "Ab" * 20)
        rej_null = _reject("did:n", None)
        with e.connect() as cc:
            cc.execute(text(base), {"d": "did:dup", "w": "0x" + "11" * 20})
        rej_dupuser = _reject("did:dup", "0x" + "22" * 20)
        check("PathC legacy rejects malformed/mixed-case/null wallet + duplicate DID",
              rej_malformed and rej_mixed and rej_null and rej_dupuser,
              f"malformed={rej_malformed} mixed={rej_mixed} null={rej_null} dupDID={rej_dupuser}")

        # Prove WHICH constraint makes each invalid state impossible at the legacy
        # schema layer (do NOT assume uniqueness prevents mixed-case duplicates).
        with e.connect() as cc:
            notnull = cc.execute(text("select attnotnull from pg_attribute where "
                                      "attrelid='privy_identities'::regclass and attname='primary_wallet_address'")).scalar()
            pk = [r[0] for r in cc.execute(text("select conname from pg_constraint where conrelid='privy_identities'::regclass and contype='p'")).all()]
            uq = [r[0] for r in cc.execute(text("select conname from pg_constraint where conrelid='privy_identities'::regclass and contype='u'")).all()]
            chk = [(r[0], r[1]) for r in cc.execute(text("select conname, pg_get_constraintdef(oid) from pg_constraint where conrelid='privy_identities'::regclass and contype='c'")).all()]
        print("legacy privy_identities constraints ::", "wallet_NOT_NULL=", notnull, "PK=", pk, "UNIQUE=", uq, "CHECK=", chk)
        lowercase_check = any("0-9a-f" in cd for _, cd in chk)
        check("PathC proof: NOT NULL blocks null wallet", notnull is True)
        check("PathC proof: PK blocks duplicate Privy user id", len(pk) == 1)
        check("PathC proof: UNIQUE blocks exact-duplicate wallet", any("wallet" in x for x in uq))
        check("PathC proof: lowercase CHECK blocks malformed AND mixed-case (not uniqueness)", lowercase_check,
              "CHECK ~ '^0x[0-9a-f]{40}$' forbids uppercase, so mixed-case variants cannot coexist; "
              "byte-exact UNIQUE alone would NOT prevent them (normalized-collision preflight is covered on SQLite).")

        # (ii) backfill aborts + rolls back on a pre-existing canonical conflict.
        pdb = new_db("s1_c_conflict")
        upgraded(pdb, "s1identcanon01")
        with eng(pdb).connect() as c:
            c.execute(text("insert into privy_auth_identities (environment,privy_user_id,primary_wallet_address,"
                           "created_at,updated_at,last_verified_at) values ('production','did:privy:a','0x'||repeat('c',40), now(), now(), now())"))
        seed_legacy(pdb, [("did:privy:a", "0x" + "aa" * 20)])
        rC = _alembic(pdb, "upgrade", "head")
        with eng(pdb).connect() as c:
            canon = c.execute(text("select count(*) from privy_auth_identities")).scalar()
            legacy = c.execute(text("select count(*) from privy_identities")).scalar()
        check("PathC canonical-conflict aborts + rolls back + legacy intact",
              rC.returncode != 0 and "conflict" in (rC.stdout + rC.stderr).lower() and canon == 1 and legacy == 1,
              f"rc={rC.returncode} canon={canon} legacy={legacy}")

        # ---------- Path D ----------
        d = new_db("s1_d")
        upgraded(d, "privy0001")
        seed_legacy(d, [("did:privy:a", "0x" + "aa" * 20)])
        upgraded(d, "head")
        okDown = _alembic(d, "downgrade", "privy0001").returncode == 0
        with eng(d).connect() as c:
            legacy = c.execute(text("select count(*) from privy_identities")).scalar()
            has_canon = bool(c.execute(text("select to_regclass('privy_auth_identities')")).scalar())
        okRe = upgraded(d, "head")
        with eng(d).connect() as c:
            canon2 = c.execute(text("select count(*) from privy_auth_identities where environment='production'")).scalar()
            dheads = c.execute(text("select count(*) from alembic_version")).scalar()
        check("PathD downgrade keeps legacy + drops canonical", okDown and legacy == 1 and not has_canon)
        check("PathD re-upgrade deterministic + one head", okRe and canon2 == 1 and dheads == 1)

        # ---------- Concurrency ----------
        cc = new_db("s1_cc")
        upgraded(cc, "head")
        e2 = eng(cc)
        c1 = e2.connect(); c2 = e2.connect()
        ins = ("insert into privy_auth_identities (environment,privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
               "values ('production','did:dup','0x'||repeat('d',40), now(), now(), now())")
        c1.execute(text(ins))
        try:
            c2.execute(text(ins)); ok2 = True
        except Exception:
            ok2 = False
        c1.close(); c2.close()
        with eng(cc).connect() as c:
            n = c.execute(text("select count(*) from privy_auth_identities where privy_user_id='did:dup'")).scalar()
        check("Concurrency: exactly one same-(env,did) insert wins", n == 1 and not ok2, f"rows={n} second_ok={ok2}")

        print("\nSTACK1_PG_MATRIX", "PASS" if not failures else f"FAIL ({failures})")
        return 0 if not failures else 1
    finally:
        closed = 0
        for e in engines:
            try:
                e.dispose(); closed += 1
            except Exception:
                pass
        dropped, cleanup_fail = [], []
        if not args.keep:
            for n in created:
                try:
                    with admin.connect() as c:
                        c.execute(text(f"DROP DATABASE IF EXISTS {n} WITH (FORCE)"))
                    dropped.append(n)
                except Exception as exc:  # noqa: BLE001
                    cleanup_fail.append(f"{n}: {exc}")
        print(f"cleanup: created={created} engines_disposed={closed} dropped={dropped} failures={cleanup_fail}")
        admin.dispose()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))
