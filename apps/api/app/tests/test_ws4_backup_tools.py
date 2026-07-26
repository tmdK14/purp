"""Phase 6 WS4 Task B: pure backup-logic unit tests.

These tests never spawn a real ``pg_dump``/``pg_restore`` -- they assert the
exact argv (syntax-validated only) and prove no password can leak into an argv
or a redacted URL. Checksum/metadata/verify logic runs locally against real
temp files.

The ``purp_admin`` package lives at the repo root (``tools/``), outside
``apps/api``'s import path, so the repo root is inserted on ``sys.path`` -- the
same approach as ``test_purp_admin_cli.py``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.purp_admin.backup_tools import (
    BackupKind,
    BackupMetadata,
    build_pg_dump_argv,
    build_pg_restore_argv,
    compute_metadata,
    read_metadata,
    redact_url,
    sha256_file,
    strip_password,
    verify_backup,
    write_metadata,
)

_URL = "postgresql://u:secretpw@h:5432/db"


# ---------------------------------------------------------------------------
# argv construction (syntax-validated; never executed).
# ---------------------------------------------------------------------------


def test_pg_dump_argv_full():
    argv = build_pg_dump_argv(_URL, BackupKind.full, "/out/dump.pgc")
    assert argv == [
        "pg_dump",
        "-Fc",
        "--no-owner",
        "--no-privileges",
        "--dbname=postgresql://u@h:5432/db",
        "--file=/out/dump.pgc",
    ]


def test_pg_dump_argv_schema():
    argv = build_pg_dump_argv(_URL, BackupKind.schema, "/out/s.pgc")
    assert argv == [
        "pg_dump",
        "--schema-only",
        "-Fc",
        "--no-owner",
        "--no-privileges",
        "--dbname=postgresql://u@h:5432/db",
        "--file=/out/s.pgc",
    ]


def test_pg_dump_argv_data():
    argv = build_pg_dump_argv(_URL, BackupKind.data, "/out/d.pgc")
    assert argv[:2] == ["pg_dump", "--data-only"]
    assert "-Fc" in argv


def test_pg_restore_argv_flags():
    argv = build_pg_restore_argv(_URL, "/in/dump.pgc", create=True, clean=True)
    assert argv == [
        "pg_restore",
        "--no-owner",
        "--no-privileges",
        "--dbname=postgresql://u@h:5432/db",
        "--create",
        "--clean",
        "/in/dump.pgc",
    ]


def test_pg_restore_argv_defaults_no_flags():
    argv = build_pg_restore_argv(_URL, "/in/dump.pgc")
    assert "--create" not in argv
    assert "--clean" not in argv
    assert argv[-1] == "/in/dump.pgc"


@pytest.mark.parametrize(
    "argv",
    [
        build_pg_dump_argv(_URL, BackupKind.full, "/o"),
        build_pg_dump_argv(_URL, BackupKind.schema, "/o"),
        build_pg_dump_argv(_URL, BackupKind.data, "/o"),
        build_pg_restore_argv(_URL, "/in", create=True, clean=True),
    ],
)
def test_no_password_in_any_argv(argv):
    assert all("secretpw" not in token for token in argv)


# ---------------------------------------------------------------------------
# URL redaction / password stripping.
# ---------------------------------------------------------------------------


def test_strip_password_removes_only_password():
    assert strip_password(_URL) == "postgresql://u@h:5432/db"


def test_redact_url_removes_password_and_query():
    assert redact_url("postgresql://u:secretpw@h:5432/db?sslmode=require") == (
        "postgresql://u@h:5432/db"
    )
    assert "secretpw" not in redact_url(_URL)


def test_redact_url_handles_missing_user_and_port():
    assert redact_url("postgresql://h/db") == "postgresql://h/db"


def test_redact_url_sqlite_unchanged():
    assert redact_url("sqlite:///tmp/x.db") == "sqlite:///tmp/x.db"


def test_strip_password_passwordless_unchanged():
    assert strip_password("postgresql://u@h:5432/db") == "postgresql://u@h:5432/db"
    assert strip_password("sqlite:///x.db") == "sqlite:///x.db"


# ---------------------------------------------------------------------------
# Checksums and metadata.
# ---------------------------------------------------------------------------


def test_sha256_file_matches_hashlib(tmp_path):
    import hashlib

    p = tmp_path / "blob.bin"
    data = b"purp-backup-payload" * 5000
    p.write_bytes(data)
    assert sha256_file(p) == hashlib.sha256(data).hexdigest()


def test_metadata_json_round_trip(tmp_path):
    meta = BackupMetadata(
        filename="dump.pgc",
        kind="full",
        sha256="a" * 64,
        size_bytes=123,
        db_server_version="PostgreSQL 16.2",
        schema_revision="abc123head",
        created_at="2026-07-26T00:00:00+00:00",
        source_environment="staging",
    )
    path = tmp_path / "dump.pgc.meta.json"
    write_metadata(meta, path)
    assert read_metadata(path) == meta
    # Round-trips through plain dict/JSON too.
    assert BackupMetadata.from_dict(json.loads(json.dumps(meta.to_dict()))) == meta


def _good_pair(tmp_path):
    dump = tmp_path / "dump.pgc"
    dump.write_bytes(b"the actual dump bytes")
    meta = compute_metadata(
        dump,
        kind=BackupKind.full,
        db_server_version="PostgreSQL 16.2",
        schema_revision="head123",
        source_environment="staging",
    )
    meta_path = tmp_path / "dump.pgc.meta.json"
    write_metadata(meta, meta_path)
    return dump, meta_path


def test_verify_backup_passes_on_good_pair(tmp_path):
    dump, meta_path = _good_pair(tmp_path)
    result = verify_backup(dump, meta_path)
    assert result.ok
    assert result.checksum_ok and result.metadata_ok
    assert result.problems == []


def test_verify_backup_detects_tampered_dump(tmp_path):
    dump, meta_path = _good_pair(tmp_path)
    dump.write_bytes(b"tampered payload with a different length")
    result = verify_backup(dump, meta_path)
    assert not result.ok
    assert not result.checksum_ok
    assert any("checksum mismatch" in p for p in result.problems)


def test_verify_backup_flags_missing_metadata(tmp_path):
    dump, _ = _good_pair(tmp_path)
    result = verify_backup(dump, tmp_path / "does-not-exist.json")
    assert not result.ok
    assert not result.metadata_ok
    assert any("metadata file missing" in p for p in result.problems)


def test_verify_backup_flags_short_metadata(tmp_path):
    dump, meta_path = _good_pair(tmp_path)
    # Blank out a required field -> metadata not ok, specific problem reported.
    data = json.loads(meta_path.read_text())
    data["schema_revision"] = ""
    meta_path.write_text(json.dumps(data))
    result = verify_backup(dump, meta_path)
    assert not result.ok
    assert not result.metadata_ok
    assert any("schema_revision" in p for p in result.problems)
