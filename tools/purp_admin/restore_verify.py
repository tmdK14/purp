"""Restore-and-verify orchestration for ``purp-admin`` (Phase 6 WS4 Task B).

This module wires the pure builders in :mod:`backup_tools` together into the
binding "restore a backup into an isolated target, then prove it is healthy"
flow, and returns a machine-readable report. It contains no ``argparse``.

Every subprocess call goes through an **injected** ``runner`` callable so the
orchestration can be exercised against a local SQLite target without ever
spawning ``pg_restore`` (no Postgres binary exists in CI). The default runner
is a thin :func:`subprocess.run` wrapper that is never invoked by the tests.

Safety invariants (binding):

* The target is guarded: the flow **refuses** to run against the live database
  (``settings.database_url`` / ``PURP_DATABASE_URL``) and, unless
  ``force_empty`` is set, against any target that is not obviously an isolated
  verification database.
* Every URL placed in the returned report is redacted with
  :func:`backup_tools.redact_url`; no password ever reaches the report.
* The verification queries (integrity, smoke) are strictly read-only.
"""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from typing import Callable

from .backup_tools import (
    build_pg_restore_argv,
    read_metadata,
    redact_url,
    strip_password,
    verify_backup,
)

__all__ = [
    "RunnerResult",
    "Runner",
    "default_runner",
    "run_restore_verify",
    "run_recovery_report",
]


@dataclass(frozen=True)
class RunnerResult:
    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str]], RunnerResult]


def default_runner(argv: list[str]) -> RunnerResult:
    """Execute ``argv`` with :func:`subprocess.run`. Never used by tests.

    Uses an argument list (never ``shell=True``). The password must be supplied
    out-of-band via ``PGPASSWORD``/``.pgpass`` -- it is never part of ``argv``.
    """
    completed = subprocess.run(argv, capture_output=True, text=True)  # noqa: S603
    return RunnerResult(
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )


# Substrings in a target's dbname that mark it as an isolated verification
# database, which the guard permits without ``force_empty``.
_ISOLATED_MARKERS = (
    "verify",
    "restore",
    "recover",
    "scratch",
    "staging_restore",
    "_tmp",
    "tmp_",
)


def _redact_argv(argv: list[str]) -> list[str]:
    """Return a copy of ``argv`` with any ``--dbname=`` value redacted.

    The argv already carries a password-stripped URL, but user@host is coarsened
    further so a report is safe to persist and share.
    """
    redacted: list[str] = []
    for token in argv:
        if token.startswith("--dbname="):
            redacted.append("--dbname=" + redact_url(token[len("--dbname="):]))
        else:
            redacted.append(token)
    return redacted


def _normalize_url(url: str) -> str:
    """Canonicalize a DB URL for a conservative equality guard.

    Strips the password, canonicalizes ``postgres``->``postgresql``, drops the
    query/fragment, removes a trailing slash, and lowercases the whole thing.
    Lowercasing is intentionally conservative for the *block* comparison: if it
    over-matches it only refuses more, never fewer, live targets.
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(strip_password((url or "").strip()))
    scheme = "postgresql" if parts.scheme.lower() in ("postgres", "postgresql") else parts.scheme.lower()
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, parts.netloc, path, "", "")).lower()


def _is_isolated_target(url: str) -> bool:
    """Heuristic: SQLite, or a Postgres target whose DBNAME bears a verification
    marker, is treated as isolated.

    WS4 review fix: the marker scan is restricted to the *dbname* (URL path)
    only. Scanning the whole URL previously let a live DB whose host or user
    merely contained e.g. ``recovery``/``staging`` masquerade as isolated.
    """
    from urllib.parse import urlsplit

    parts = urlsplit((url or "").strip())
    if parts.scheme.lower().startswith("sqlite"):
        return True
    dbname = parts.path.lstrip("/").lower()
    return any(marker in dbname for marker in _ISOLATED_MARKERS)


def _live_urls() -> set[str]:
    urls: set[str] = set()
    try:
        from app.config import settings  # lazy: keep tools import-light

        if settings.database_url:
            urls.add(settings.database_url)
    except Exception:  # pragma: no cover - config import is environment-specific
        pass
    env_url = os.environ.get("PURP_DATABASE_URL")
    if env_url:
        urls.add(env_url)
    return urls


def _make_engine(url: str):
    from sqlalchemy import create_engine

    if url.lower().startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url)


def _default_smoke(session) -> dict:
    """Read-only smoke queries: count vaults and users. Never writes."""
    from sqlmodel import select

    from app.v1.models import User, Vault

    vault_count = len(session.exec(select(Vault)).all())
    user_count = len(session.exec(select(User)).all())
    return {"ok": True, "vault_count": vault_count, "user_count": user_count}


def run_restore_verify(
    *,
    backup_dump: str,
    backup_meta: str,
    target_url: str,
    runner: Runner = default_runner,
    integrity_fn: Callable | None = None,
    migrate_fn: Callable | None = None,
    smoke_fn: Callable | None = None,
    skip_restore_exec: bool = False,
    force_empty: bool = False,
) -> dict:
    """Restore ``backup_dump`` into ``target_url`` and verify the result.

    Returns a machine-readable report. Short-circuits (with ``ok=False`` and a
    ``stage`` marker) when the backup fails checksum/metadata verification or
    when the target guard refuses the destination.

    ``skip_restore_exec`` skips the actual ``pg_restore`` invocation -- the
    SQLite orchestration path uses this: it points ``target_url`` at a database
    the caller has *already migrated* (SQLite cannot ingest a Postgres custom
    dump), while still recording the argv that *would* have run. The default
    Postgres path leaves it False so ``runner(argv)`` performs the restore.
    """
    from sqlmodel import Session

    from app.v1.recovery.integrity import run_integrity
    from app.v1.recovery.report import build_report

    if integrity_fn is None:
        integrity_fn = run_integrity
    if smoke_fn is None:
        smoke_fn = _default_smoke

    started = time.perf_counter()
    stages: list[dict] = []
    redacted_target = redact_url(target_url)

    # --- Stage 1: verify the backup artifact (checksum + metadata) ----------
    t0 = time.perf_counter()
    verify = verify_backup(backup_dump, backup_meta)
    verify_ms = (time.perf_counter() - t0) * 1000
    stages.append({
        "name": "verify_backup",
        "ok": verify.ok,
        "checksum_ok": verify.checksum_ok,
        "metadata_ok": verify.metadata_ok,
        "problems": list(verify.problems),
    })
    if not verify.ok:
        return {
            "ok": False,
            "stage": "verify_backup",
            "stages": stages,
            "target": redacted_target,
            "problems": list(verify.problems),
            "timings": {"verify_ms": verify_ms, "restore_ms": 0.0,
                        "total_ms": (time.perf_counter() - started) * 1000},
        }

    metadata = read_metadata(backup_meta)

    # --- Stage 2: guard the target -----------------------------------------
    guard_problems: list[str] = []
    if not target_url:
        guard_problems.append("target_url is required (no implicit default)")
    normalized_target = _normalize_url(target_url)
    if normalized_target and normalized_target in {_normalize_url(u) for u in _live_urls()}:
        guard_problems.append(
            "refusing to restore over the live database (target_url matches "
            "settings.database_url / PURP_DATABASE_URL after normalization)"
        )
    if target_url and not force_empty and not _is_isolated_target(target_url):
        guard_problems.append(
            "target is not obviously an isolated verification database; pass "
            "force_empty=True to override"
        )
    guard_ok = not guard_problems
    stages.append({"name": "guard_target", "ok": guard_ok, "problems": guard_problems})
    if not guard_ok:
        return {
            "ok": False,
            "stage": "guard_target",
            "stages": stages,
            "target": redacted_target,
            "problems": guard_problems,
            "backup": metadata.to_dict(),
            "timings": {"verify_ms": verify_ms, "restore_ms": 0.0,
                        "total_ms": (time.perf_counter() - started) * 1000},
        }

    # --- Stage 3: restore ---------------------------------------------------
    restore_argv = build_pg_restore_argv(target_url, backup_dump)
    redacted_argv = _redact_argv(restore_argv)
    restore_ms = 0.0
    restore_stage: dict = {
        "name": "restore",
        "ok": True,
        "executed": not skip_restore_exec,
        "argv": redacted_argv,
    }
    if skip_restore_exec:
        restore_stage["note"] = "restore not executed; target assumed pre-migrated"
    else:
        t0 = time.perf_counter()
        result = runner(restore_argv)
        restore_ms = (time.perf_counter() - t0) * 1000
        restore_stage["ok"] = result.returncode == 0
        restore_stage["returncode"] = result.returncode
        if result.returncode != 0:
            restore_stage["stderr"] = result.stderr
    stages.append(restore_stage)

    engine = _make_engine(target_url)

    # --- Stage 4: alembic head verification (+ Stage 5 drift signal) --------
    if migrate_fn is not None:
        migrate_fn(target_url)

    from app import database

    diag = database.diagnose_migration_state(target_engine=engine)
    pending = diag.get("pending") or []
    partial = any(p.get("partial") for p in pending)
    heads_match = diag.get("current_revision") == diag.get("head_revision")
    alembic_ok = heads_match and not partial and not pending
    alembic = {
        "ok": alembic_ok,
        "current_revision": diag.get("current_revision"),
        "head_revision": diag.get("head_revision"),
        "heads_match": heads_match,
        "partial": partial,
        # ORM/schema drift signal: the diagnose result's pending set. A clean
        # restored target at head has no pending revisions; any entry here means
        # the restored schema drifts from the model's declared head.
        "pending": pending,
        "drift": bool(pending),
    }
    stages.append({"name": "alembic_head", "ok": alembic_ok,
                   "current_revision": alembic["current_revision"],
                   "head_revision": alembic["head_revision"],
                   "drift": alembic["drift"]})

    # --- Stage 6 + 7: integrity + read-only smoke ---------------------------
    integrity_report: dict = {}
    smoke: dict = {}
    integrity_ok = False
    with Session(engine) as session:
        report = integrity_fn(session)
        integrity_report = build_report(report, redacted=True)
        integrity_ok = bool(integrity_report.get("ok"))
        stages.append({"name": "integrity", "ok": integrity_ok,
                       "counts_by_severity": integrity_report.get("counts_by_severity")})

        smoke = smoke_fn(session)
        stages.append({"name": "smoke", "ok": bool(smoke.get("ok", True))})

    total_ms = (time.perf_counter() - started) * 1000
    ok = all(stage["ok"] for stage in stages) and integrity_ok

    return {
        "ok": ok,
        "stages": stages,
        "target": redacted_target,
        "alembic": alembic,
        "integrity": integrity_report,
        "smoke": smoke,
        "restore_argv": redacted_argv,
        "timings": {
            "restore_ms": restore_ms,
            "verify_ms": verify_ms,
            "total_ms": total_ms,
        },
        "backup": metadata.to_dict(),
    }


def run_recovery_report(
    *,
    database_url: str,
    redacted: bool = True,
    integrity_fn: Callable | None = None,
) -> dict:
    """Run the read-only recovery integrity suite against ``database_url``.

    Opens a session on a locally created engine, runs ``run_integrity`` (or an
    injected ``integrity_fn``), and returns the rendered report dict. The
    returned ``target`` URL is always redacted.
    """
    from sqlmodel import Session

    from app.v1.recovery.integrity import run_integrity
    from app.v1.recovery.report import build_report

    if integrity_fn is None:
        integrity_fn = run_integrity

    engine = _make_engine(database_url)
    with Session(engine) as session:
        report = integrity_fn(session)
        rendered = build_report(report, redacted=redacted)
    rendered["target"] = redact_url(database_url)
    return rendered
