"""Phase 6 WS4 Task B: restore-verify orchestration tests.

No Postgres or ``pg_restore`` binary exists here, so the restore step is driven
against a temp **SQLite** target with ``skip_restore_exec=True`` (the target is
pre-migrated with the real Alembic chain) and a fake ``runner`` that only
records argv. The tests prove: a clean migrated empty DB reports ``ok=True``;
the backup-verify checksum guard short-circuits; the live-DB guard refuses;
recorded argv carries no password; and the flow writes nothing.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, select

from app import database
from app.v1.models import User, Vault
from app.v1.recovery.integrity import run_integrity

_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.purp_admin.backup_tools import (
    BackupKind,
    compute_metadata,
    write_metadata,
)
from tools.purp_admin.restore_verify import (
    RunnerResult,
    run_recovery_report,
    run_restore_verify,
)


def _clean_settings() -> SimpleNamespace:
    """Recovery-safe: all live-execution gates off (see test_recovery_integrity)."""
    return SimpleNamespace(
        restricted_live_enabled=False,
        public_live_enabled=False,
        agent_live_trading_enabled=False,
    )


def _clean_integrity(session):
    return run_integrity(session, settings=_clean_settings())


class _RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> RunnerResult:
        self.calls.append(list(argv))
        return RunnerResult(returncode=0, stdout="", stderr="")


@pytest.fixture()
def migrated_sqlite(tmp_path, monkeypatch):
    """A temp SQLite file migrated to Alembic head, plus its URL."""
    db_path = tmp_path / "restore_target.db"
    url = f"sqlite:///{db_path}"
    engine = create_engine(url, connect_args={"check_same_thread": False})
    monkeypatch.setattr(database, "engine", engine)
    import app.models  # noqa: F401  -- register metadata
    database.migrate()
    return url


@pytest.fixture()
def good_backup(tmp_path):
    """A checksum-valid dump + sidecar (bytes are arbitrary; never restored)."""
    dump = tmp_path / "backup.pgc"
    dump.write_bytes(b"opaque custom-format dump bytes")
    meta = compute_metadata(
        dump,
        kind=BackupKind.full,
        db_server_version="PostgreSQL 16.2",
        schema_revision="head",
        source_environment="staging",
    )
    meta_path = tmp_path / "backup.pgc.meta.json"
    write_metadata(meta, meta_path)
    return str(dump), str(meta_path)


def test_clean_migrated_target_reports_ok(migrated_sqlite, good_backup):
    dump, meta = good_backup
    runner = _RecordingRunner()
    report = run_restore_verify(
        backup_dump=dump,
        backup_meta=meta,
        target_url=migrated_sqlite,
        runner=runner,
        integrity_fn=_clean_integrity,
        skip_restore_exec=True,
    )
    assert report["ok"] is True
    assert report["alembic"]["current_revision"] == report["alembic"]["head_revision"]
    assert report["alembic"]["drift"] is False
    assert report["integrity"]["ok"] is True
    # skip_restore_exec means the fake runner is never called.
    assert runner.calls == []
    # Read-only: the empty DB stays empty.
    assert report["smoke"]["vault_count"] == 0
    assert report["smoke"]["user_count"] == 0


def test_restore_argv_recorded_without_password(migrated_sqlite, good_backup):
    dump, meta = good_backup
    report = run_restore_verify(
        backup_dump=dump,
        backup_meta=meta,
        target_url=migrated_sqlite,
        runner=_RecordingRunner(),
        integrity_fn=_clean_integrity,
        skip_restore_exec=True,
    )
    argv = report["restore_argv"]
    assert argv[0] == "pg_restore"
    assert all("secretpw" not in tok and "password" not in tok.lower() for tok in argv)


def test_bad_checksum_short_circuits(migrated_sqlite, good_backup, tmp_path):
    dump, meta = good_backup
    # Tamper the dump after the sidecar was written -> checksum mismatch.
    Path(dump).write_bytes(b"tampered")
    report = run_restore_verify(
        backup_dump=dump,
        backup_meta=meta,
        target_url=migrated_sqlite,
        runner=_RecordingRunner(),
        integrity_fn=_clean_integrity,
        skip_restore_exec=True,
    )
    assert report["ok"] is False
    assert report["stage"] == "verify_backup"
    assert any("checksum mismatch" in p for p in report["problems"])


def test_live_db_guard_refuses(good_backup):
    from app.config import settings

    dump, meta = good_backup
    report = run_restore_verify(
        backup_dump=dump,
        backup_meta=meta,
        target_url=settings.database_url,
        runner=_RecordingRunner(),
        integrity_fn=_clean_integrity,
        skip_restore_exec=True,
    )
    assert report["ok"] is False
    assert report["stage"] == "guard_target"
    assert any("live database" in p for p in report["problems"])


def test_run_recovery_report_redacted_dict(migrated_sqlite):
    report = run_recovery_report(
        database_url=migrated_sqlite,
        redacted=True,
        integrity_fn=_clean_integrity,
    )
    assert report["ok"] is True
    assert "target" in report
    assert "secretpw" not in report["target"]


def test_flow_writes_nothing(migrated_sqlite, good_backup):
    dump, meta = good_backup
    run_restore_verify(
        backup_dump=dump,
        backup_meta=meta,
        target_url=migrated_sqlite,
        runner=_RecordingRunner(),
        integrity_fn=_clean_integrity,
        skip_restore_exec=True,
    )
    engine = create_engine(migrated_sqlite, connect_args={"check_same_thread": False})
    with Session(engine) as session:
        assert session.exec(select(Vault)).all() == []
        assert session.exec(select(User)).all() == []
