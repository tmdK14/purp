"""Stack 1 identity-model + backfill tests (SQLite).

Covers the canonical ``PrivyAuthIdentity`` constraints and the
``privy_identities -> privy_auth_identities`` backfill migration: Path B (legacy
rows mapped + normalized under environment=production), idempotency/rollback, and
Path C conflict cases (malformed wallet, mixed-case duplicate, pre-existing
canonical conflict) which must abort safely. PostgreSQL 16 Path A/B/C/D +
concurrency run in CI via scripts/stack1_pg_matrix.py.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import PrivyAuthIdentity

_API_DIR = Path(__file__).resolve().parents[2]  # apps/api


def _alembic(db_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PURP_DATABASE_URL=f"sqlite:///{db_path.as_posix()}")
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=str(_API_DIR), env=env, capture_output=True, text=True,
    )


def _seed_legacy(db_path: Path, rows: list[tuple[str, str]]):
    eng = create_engine(f"sqlite:///{db_path.as_posix()}")
    from sqlalchemy import text
    with eng.begin() as c:
        for did, wallet in rows:
            c.execute(text(
                "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
                "values (:d,:w,datetime('now'),datetime('now'),datetime('now'))"
            ), {"d": did, "w": wallet})
    eng.dispose()


def _canonical(db_path: Path):
    eng = create_engine(f"sqlite:///{db_path.as_posix()}")
    from sqlalchemy import text
    with eng.connect() as c:
        rows = c.execute(text(
            "select privy_user_id, primary_wallet_address, environment from privy_auth_identities order by id"
        )).all()
    eng.dispose()
    return rows


# --------------------------------------------------------------------------- #
# canonical model constraints
# --------------------------------------------------------------------------- #
@pytest.fixture()
def mem():
    eng = create_engine("sqlite://")
    SQLModel.metadata.create_all(eng)
    with Session(eng) as s:
        yield s


def _ident(**kw):
    base = dict(environment="production", privy_user_id="did:1",
                primary_wallet_address="0x" + "a" * 40)
    base.update(kw)
    return PrivyAuthIdentity(**base)


def test_env_scoped_unique_did(mem):
    mem.add(_ident(privy_user_id="did:x", primary_wallet_address="0x" + "1" * 40)); mem.commit()
    mem.add(_ident(privy_user_id="did:x", primary_wallet_address="0x" + "2" * 40))
    with pytest.raises(IntegrityError):
        mem.commit()


def test_env_scoped_unique_wallet(mem):
    mem.add(_ident(privy_user_id="did:a", primary_wallet_address="0x" + "3" * 40)); mem.commit()
    mem.add(_ident(privy_user_id="did:b", primary_wallet_address="0x" + "3" * 40))
    with pytest.raises(IntegrityError):
        mem.commit()


def test_same_did_different_environment_allowed(mem):
    mem.add(_ident(environment="staging", privy_user_id="did:e", primary_wallet_address="0x" + "4" * 40)); mem.commit()
    mem.add(_ident(environment="production", privy_user_id="did:e", primary_wallet_address="0x" + "4" * 40))
    mem.commit()  # env-scoped: no collision
    assert len(mem.exec(select(PrivyAuthIdentity).where(PrivyAuthIdentity.privy_user_id == "did:e")).all()) == 2


# --------------------------------------------------------------------------- #
# backfill: Path B + idempotency/rollback
# --------------------------------------------------------------------------- #
def test_backfill_path_b_maps_and_normalizes(tmp_path):
    db = tmp_path / "b.db"
    assert _alembic(db, "upgrade", "privy0001").returncode == 0
    _seed_legacy(db, [("did:privy:a", "0x" + "aa" * 20), ("did:privy:b", "0x" + "bb" * 20)])
    assert _alembic(db, "upgrade", "head").returncode == 0
    rows = _canonical(db)
    assert {(d, w, e) for d, w, e in rows} == {
        ("did:privy:a", "0x" + "aa" * 20, "production"),
        ("did:privy:b", "0x" + "bb" * 20, "production"),
    }


def test_backfill_rollback_keeps_legacy_and_reupgrade_is_deterministic(tmp_path):
    db = tmp_path / "r.db"
    _alembic(db, "upgrade", "privy0001")
    _seed_legacy(db, [("did:privy:a", "0x" + "aa" * 20)])
    _alembic(db, "upgrade", "head")
    assert len(_canonical(db)) == 1
    assert _alembic(db, "downgrade", "privy0001").returncode == 0
    # legacy retained after downgrade
    from sqlalchemy import text
    eng = create_engine(f"sqlite:///{db.as_posix()}")
    with eng.connect() as c:
        assert c.execute(text("select count(*) from privy_identities")).scalar() == 1
    eng.dispose()
    assert _alembic(db, "upgrade", "head").returncode == 0
    assert len(_canonical(db)) == 1  # deterministic


def test_backfill_empty_legacy_is_noop(tmp_path):
    db = tmp_path / "e.db"
    _alembic(db, "upgrade", "privy0001")
    assert _alembic(db, "upgrade", "head").returncode == 0
    assert _canonical(db) == []


# --------------------------------------------------------------------------- #
# Path C: conflicts must abort safely (canonical stays empty; sanitized message)
# --------------------------------------------------------------------------- #
def test_backfill_aborts_on_malformed_wallet(tmp_path):
    db = tmp_path / "m.db"
    _alembic(db, "upgrade", "privy0001")
    _seed_legacy(db, [("did:privy:a", "0xshort")])
    r = _alembic(db, "upgrade", "head")
    assert r.returncode != 0
    assert "malformed" in (r.stdout + r.stderr).lower()
    assert _canonical(db) == []  # rolled back, no partial rows


def test_backfill_aborts_on_mixed_case_wallet_collision(tmp_path):
    db = tmp_path / "c.db"
    _alembic(db, "upgrade", "privy0001")
    # two distinct legacy rows whose addresses normalize to the same wallet
    _seed_legacy(db, [("did:privy:a", "0x" + "Ab" * 20), ("did:privy:b", "0x" + "aB" * 20)])
    r = _alembic(db, "upgrade", "head")
    assert r.returncode != 0
    assert "collision" in (r.stdout + r.stderr).lower()
    assert _canonical(db) == []


def test_backfill_aborts_on_preexisting_canonical_conflict(tmp_path):
    db = tmp_path / "p.db"
    _alembic(db, "upgrade", "s1identcanon01")  # canonical table exists, backfill not yet run
    from sqlalchemy import text
    eng = create_engine(f"sqlite:///{db.as_posix()}")
    with eng.begin() as c:
        # pre-existing canonical row: same DID bound to a DIFFERENT wallet
        c.execute(text(
            "insert into privy_auth_identities (environment,privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
            "values ('production','did:privy:a','0x'||replace(hex(zeroblob(20)),'00','cc'),datetime('now'),datetime('now'),datetime('now'))"
        ))
        c.execute(text(
            "insert into privy_identities (privy_user_id,primary_wallet_address,created_at,updated_at,last_verified_at) "
            "values ('did:privy:a','0x'||replace(hex(zeroblob(20)),'00','aa'),datetime('now'),datetime('now'),datetime('now'))"
        ))
    eng.dispose()
    r = _alembic(db, "upgrade", "head")
    assert r.returncode != 0
    assert "conflict" in (r.stdout + r.stderr).lower()


def test_offline_sql_render_is_review_only_and_uses_canonical_literal():
    """`alembic upgrade --sql` (offline) renders review-only DDL/DML: it uses the
    canonical 'production' env literal, contains NO identity values or secrets,
    and does NOT run the data-dependent preflight (proving offline != online
    validation). Production execution MUST use the online migration path."""
    import re as _re
    env = dict(os.environ, PURP_DATABASE_URL="postgresql+psycopg://u:p@localhost:5432/nodb")
    r = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "privy0001:head", "--sql"],
                       cwd=str(_API_DIR), env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    sql = r.stdout
    assert "CREATE TABLE privy_auth_identities" in sql
    assert "INSERT INTO privy_auth_identities" in sql and "'production'" in sql
    # REVIEW-ONLY: the data-conflict preflight does not run offline
    assert "SELECT count(*) FROM privy_identities" not in sql
    # no identity values or secret material in offline output
    assert not _re.search(r"did:privy|0x[0-9a-f]{40}|BEGIN [A-Z ]*PRIVATE KEY|password", sql)
