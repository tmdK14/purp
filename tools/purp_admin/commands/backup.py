"""``purp-admin backup create|verify`` -- local PostgreSQL logical backups.

Diagnostic/operational only: these commands never touch the API and never
mutate domain state. ``create`` builds (and, with ``--execute``, runs) a
``pg_dump`` and writes a checksummed metadata sidecar; ``verify`` re-checks a
dump against its sidecar. Credentials are never placed in argv or printed --
supply the password via ``PGPASSWORD``/``~/.pgpass`` (see ``backup_tools``).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from ..backup_tools import (
    BackupKind,
    build_pg_dump_argv,
    compute_metadata,
    redact_url,
    sha256_file,
    verify_backup,
    write_metadata,
)
from ..restore_verify import RunnerResult, default_runner
from ._local import (
    LocalCommandError,
    require_environment_for_db,
    require_reason,
    resolve_backup_dir,
    resolve_database_url,
)


def _print(payload: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for key, value in payload.items():
            print(f"{key}: {value}")


def _timestamped_name(kind: BackupKind) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"purp-{kind.value}-{stamp}.dump"


def _db_server_version(url: str) -> str:
    """Best-effort Postgres server version via a short read-only connection.

    Returns an empty string for sqlite or when the DB is unreachable; the
    dump metadata still records everything else. Never raises to the caller.
    """
    from sqlalchemy import create_engine, text

    if url.startswith("sqlite"):
        return "sqlite (logical backup not applicable)"
    try:
        engine = create_engine(url)
        with engine.connect() as conn:
            return str(conn.execute(text("SELECT version()")).scalar() or "")
    except Exception:  # noqa: BLE001 - metadata is best-effort, never fatal
        return ""


def _schema_revision(url: str) -> str:
    from sqlalchemy import create_engine

    from app.database import diagnose_migration_state

    try:
        engine = create_engine(url)
        state = diagnose_migration_state(target_engine=engine)
        return str(state.get("current_revision") or state.get("head_revision") or "")
    except Exception:  # noqa: BLE001
        return ""


def run_backup_create(args: argparse.Namespace) -> int:
    try:
        reason = require_reason(args)
        url = resolve_database_url(args.database_url)
        require_environment_for_db(url, args)
    except LocalCommandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    kind = BackupKind(args.kind)
    backup_dir = resolve_backup_dir(args.output_dir)
    if not backup_dir:
        print(
            "error: no backup directory (pass --output-dir or set PURP_BACKUP_DIR)",
            file=sys.stderr,
        )
        return 2
    out_dir = Path(backup_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / _timestamped_name(kind)

    argv = build_pg_dump_argv(url, kind, str(out_path))
    # argv is already password-free; redact the URL token purely for display.
    display_argv = [
        f"--dbname={redact_url(url)}" if tok.startswith("--dbname=") else tok
        for tok in argv
    ]

    payload: dict = {
        "command": "backup create",
        "reason": reason,
        "kind": kind.value,
        "target": redact_url(url),
        "environment": getattr(args, "environment", None) or "development",
        "output": str(out_path),
        "pg_dump_argv": " ".join(display_argv),
    }

    if not args.execute:
        payload["executed"] = False
        payload["note"] = (
            "dry-run: pg_dump argv constructed but NOT executed "
            "(pass --execute to run against a reachable PostgreSQL)"
        )
        _print(payload, as_json=args.json)
        return 0

    runner = getattr(args, "_runner", None) or default_runner
    result: RunnerResult = runner(argv)
    payload["executed"] = True
    payload["returncode"] = result.returncode
    if result.returncode != 0 or not out_path.exists():
        payload["ok"] = False
        payload["stderr"] = (result.stderr or "").strip()[:2000]
        _print(payload, as_json=args.json)
        return 1

    meta = compute_metadata(
        out_path,
        kind=kind,
        db_server_version=_db_server_version(url),
        schema_revision=_schema_revision(url),
        source_environment=getattr(args, "environment", None) or "development",
    )
    meta_path = Path(str(out_path) + ".meta.json")
    write_metadata(meta, meta_path)
    sha_path = Path(str(out_path) + ".sha256")
    sha_path.write_text(f"{meta.sha256}  {out_path.name}\n", encoding="utf-8")

    payload["ok"] = True
    payload["sha256"] = meta.sha256
    payload["size_bytes"] = meta.size_bytes
    payload["metadata"] = str(meta_path)
    _print(payload, as_json=args.json)
    return 0


def run_backup_verify(args: argparse.Namespace) -> int:
    dump = Path(args.dump)
    meta = Path(args.meta) if args.meta else Path(str(dump) + ".meta.json")
    result = verify_backup(dump, meta)
    payload = {
        "command": "backup verify",
        "dump": str(dump),
        "metadata": str(meta),
        "ok": result.ok,
        "checksum_ok": result.checksum_ok,
        "metadata_ok": result.metadata_ok,
        "problems": result.problems,
    }
    if result.ok and dump.exists():
        payload["sha256"] = sha256_file(dump)
    _print(payload, as_json=args.json)
    return 0 if result.ok else 1
