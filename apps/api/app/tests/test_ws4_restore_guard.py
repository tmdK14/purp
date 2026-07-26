"""WS4 review regression: the restore live-DB guard must not be bypassable by
URL formatting, and the isolation heuristic must inspect only the dbname."""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.purp_admin import backup_tools as bt  # noqa: E402
from tools.purp_admin import restore_verify as rv  # noqa: E402


def test_normalize_url_defeats_formatting_bypasses():
    live = "postgresql://purp:secret@db.internal:5432/purp"
    # Same DB, different formatting -> must normalize equal.
    assert rv._normalize_url("postgres://purp@db.internal:5432/purp/") == rv._normalize_url(live)
    assert rv._normalize_url("postgresql://purp:OTHERpw@DB.INTERNAL:5432/purp") == rv._normalize_url(live)
    # Different DB -> must NOT be equal.
    assert rv._normalize_url("postgresql://purp@db.internal:5432/purp_verify") != rv._normalize_url(live)
    # Password never survives normalization.
    assert "secret" not in rv._normalize_url(live)


def test_isolation_scan_ignores_host_and_user():
    # Host/user containing a marker must NOT make a live DB look isolated.
    assert rv._is_isolated_target("postgresql://restore_admin@db.recovery.internal:5432/purp") is False
    # Only a marker in the DBNAME counts.
    assert rv._is_isolated_target("postgresql://u@prod-host:5432/purp_verify") is True
    assert rv._is_isolated_target("sqlite:///./anything.db") is True


def _good_backup(tmp_path):
    dump = tmp_path / "g.dump"
    dump.write_bytes(b"PGDMP" * 50)
    meta = bt.compute_metadata(dump, kind="full", db_server_version="PG16",
                               schema_revision="ws2admin0001", source_environment="development")
    meta_path = tmp_path / "g.dump.meta.json"
    bt.write_metadata(meta, meta_path)
    return str(dump), str(meta_path)


def test_guard_blocks_normalized_live_url(tmp_path, monkeypatch):
    monkeypatch.setenv("PURP_DATABASE_URL", "postgresql://purp:secret@db.internal:5432/purp")
    dump, meta = _good_backup(tmp_path)
    # Target is the same DB, formatted differently + password delegated away.
    report = rv.run_restore_verify(
        backup_dump=dump, backup_meta=meta,
        target_url="postgres://purp@db.internal:5432/purp/",
        skip_restore_exec=True,
    )
    assert report["ok"] is False
    assert report["stage"] == "guard_target"


def test_guard_requires_force_empty_for_nonmarker_postgres(tmp_path, monkeypatch):
    monkeypatch.setenv("PURP_DATABASE_URL", "sqlite:///./purp.db")
    dump, meta = _good_backup(tmp_path)
    # A non-marker Postgres target whose host merely mentions "recovery".
    report = rv.run_restore_verify(
        backup_dump=dump, backup_meta=meta,
        target_url="postgresql://u@db.recovery.internal:5432/purp",
        skip_restore_exec=True,
    )
    assert report["ok"] is False
    assert report["stage"] == "guard_target"
