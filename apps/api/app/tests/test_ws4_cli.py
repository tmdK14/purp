"""CLI-layer tests for the WS4 local commands (backup / restore / recovery).

These exercise the argparse glue and exit-code mapping. The heavy backup/
restore *logic* is tested directly in ``test_ws4_backup_tools.py`` /
``test_ws4_restore_verify.py``; here the orchestration entry points are
monkeypatched so the glue is tested in isolation.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

# Make the repo-root `tools` package importable, exactly like test_purp_admin_cli.
_REPO_ROOT = Path(__file__).resolve().parents[4]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import tools.purp_admin.__main__ as cli  # noqa: E402
from tools.purp_admin import backup_tools, restore_verify  # noqa: E402
from tools.purp_admin.commands import backup as backup_cmd  # noqa: E402


def test_backup_create_dryrun_redacts_password(capsys, tmp_path):
    rc = cli.main([
        "backup", "create",
        "--database-url", "postgresql://u:secretpw@dbhost:5432/purp",
        "--environment", "staging",
        "--output-dir", str(tmp_path),
        "--reason", "nightly drill",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "secretpw" not in out          # password never printed
    assert "executed: False" in out       # dry-run
    assert "postgresql://u@dbhost:5432/purp" in out  # redacted dbname shown


def test_backup_create_remote_without_environment_is_refused(capsys):
    rc = cli.main([
        "backup", "create",
        "--database-url", "postgresql://u:secretpw@dbhost:5432/purp",
        "--reason", "x",
    ])
    err = capsys.readouterr().err
    assert rc == 2
    assert "secretpw" not in err
    assert "--environment" in err


def test_backup_create_execute_writes_sidecars(tmp_path):
    dump_url = "sqlite:///./_ws4_cli_src.db"

    def fake_runner(argv):
        for tok in argv:
            if tok.startswith("--file="):
                Path(tok[len("--file="):]).write_bytes(b"PGDMP-fake-bytes")
        return restore_verify.RunnerResult(returncode=0, stdout="", stderr="")

    ns = argparse.Namespace(
        database_url=dump_url, kind="full", output_dir=str(tmp_path),
        reason="drill", environment=None, confirm=False, execute=True, json=False,
    )
    ns._runner = fake_runner
    rc = backup_cmd.run_backup_create(ns)
    assert rc == 0
    dumps = list(tmp_path.glob("purp-full-*.dump"))
    assert len(dumps) == 1
    meta = Path(str(dumps[0]) + ".meta.json")
    sha = Path(str(dumps[0]) + ".sha256")
    assert meta.exists() and sha.exists()
    loaded = backup_tools.read_metadata(meta)
    assert loaded.sha256 == backup_tools.sha256_file(dumps[0])


def test_backup_verify_good_then_tampered(tmp_path, capsys):
    dump = tmp_path / "b.dump"
    dump.write_bytes(b"hello-backup")
    meta = backup_tools.compute_metadata(
        dump, kind="full", db_server_version="PostgreSQL 16",
        schema_revision="abc123", source_environment="development",
    )
    meta_path = tmp_path / "b.dump.meta.json"
    backup_tools.write_metadata(meta, meta_path)

    assert cli.main(["backup", "verify", "--dump", str(dump)]) == 0
    capsys.readouterr()

    dump.write_bytes(b"hello-backup-TAMPERED")
    rc = cli.main(["backup", "verify", "--dump", str(dump)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "checksum mismatch" in out


def test_restore_verify_glue_exit_codes(monkeypatch):
    calls = {}

    def fake(**kwargs):
        calls.update(kwargs)
        return {"ok": kwargs["target_url"].endswith("good.db")}

    monkeypatch.setattr(restore_verify, "run_restore_verify", fake)

    rc_ok = cli.main([
        "restore", "verify", "--dump", "x.dump",
        "--target-url", "sqlite:///verify_good.db",
        "--reason", "drill", "--skip-restore-exec",
    ])
    assert rc_ok == 0
    assert calls["skip_restore_exec"] is True
    assert calls["target_url"] == "sqlite:///verify_good.db"

    rc_bad = cli.main([
        "restore", "verify", "--dump", "x.dump",
        "--target-url", "sqlite:///verify_bad.db",
        "--reason", "drill", "--skip-restore-exec",
    ])
    assert rc_bad == 1


def test_recovery_report_glue_exit_codes(monkeypatch):
    monkeypatch.setattr(
        restore_verify, "run_recovery_report",
        lambda **kw: {"ok": True, "counts_by_severity": {}, "checks_run": [], "findings": []},
    )
    assert cli.main(["recovery", "report", "--database-url", "sqlite:///x.db"]) == 0

    monkeypatch.setattr(
        restore_verify, "run_recovery_report",
        lambda **kw: {"ok": False, "counts_by_severity": {"critical": 1}, "checks_run": [], "findings": []},
    )
    assert cli.main(["recovery", "report", "--database-url", "sqlite:///x.db"]) == 3


def test_recovery_report_full_requires_output(capsys):
    rc = cli.main(["recovery", "report", "--database-url", "sqlite:///x.db", "--full"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "--output" in err
