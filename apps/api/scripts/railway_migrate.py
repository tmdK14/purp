"""In-Railway migration job (Plan 6, item 11).

Runs INSIDE Railway networking (the Postgres host is private). Wired as the API
service's pre-deploy command so a failed migration blocks the deploy from becoming
healthy. It is NON-destructive: it never downgrades the shared staging database.

Steps: wait for Postgres readiness -> print server version (no credentials) ->
alembic heads -> upgrade head -> current -> assert exactly one head -> alembic check
-> exit non-zero on any failure.
"""
from __future__ import annotations

import os
import sys
import time

from sqlalchemy import create_engine, text


def _db_url() -> str:
    url = os.environ.get("DATABASE_URL") or os.environ.get("PURP_DATABASE_URL") or ""
    if not url:
        print("FATAL: DATABASE_URL not set", file=sys.stderr)
        sys.exit(2)
    # SQLAlchemy needs a driver. Prefer psycopg (v3, installed in the API image);
    # fall back to psycopg2 if only that is present.
    if url.startswith("postgresql://"):
        for mod, prefix in (("psycopg", "postgresql+psycopg://"), ("psycopg2", "postgresql+psycopg2://")):
            try:
                __import__(mod)
                return url.replace("postgresql://", prefix, 1)
            except Exception:  # noqa: BLE001
                continue
    return url


def _wait_ready(url: str, attempts: int = 30, delay: float = 2.0) -> None:
    eng = create_engine(url, pool_pre_ping=True)
    for i in range(1, attempts + 1):
        try:
            with eng.connect() as c:
                try:
                    ver = c.execute(text("show server_version")).scalar()
                except Exception:  # non-postgres (e.g. sqlite local validation)
                    c.execute(text("select 1"))
                    ver = "n/a"
                print(f"[migrate] DB ready; server_version={ver}")
                return
        except Exception as exc:  # noqa: BLE001
            print(f"[migrate] waiting for Postgres ({i}/{attempts}): {type(exc).__name__}")
            time.sleep(delay)
    print("FATAL: Postgres not ready", file=sys.stderr)
    sys.exit(3)


def _alembic(*args: str) -> None:
    from alembic import command
    from alembic.config import Config

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # apps/api
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "alembic"))
    getattr(command, args[0])(cfg, *args[1:])


def main() -> int:
    url = _db_url()
    _wait_ready(url)

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cfg = Config(os.path.join(here, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    print(f"[migrate] alembic heads: {heads}")
    if len(heads) != 1:
        print(f"FATAL: expected exactly one head, found {heads}", file=sys.stderr)
        return 4

    print("[migrate] upgrade head ...")
    _alembic("upgrade", "head")
    print("[migrate] current:")
    _alembic("current")
    print("[migrate] check (no drift) ...")
    _alembic("check")
    print("[migrate] OK — schema at head, no drift.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
