"""Network-free tests for the build attestation generator.

The generator runs against a CLEAN export archive at deploy time and records
per-service provenance into ``build_info.json``. These tests build a minimal
export tree in ``tmp_path`` (real ``artifact_hash`` + real scanner copied from
this repo), generate the attestation, prove ``--check`` verifies it, and prove
a post-attestation edit is caught (fail closed).
"""
from __future__ import annotations

import json
import pytest
import shutil
import sys
from pathlib import Path

# Make the script importable regardless of the pytest working directory.
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _SCRIPTS_DIR.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import make_build_attestation as mod  # noqa: E402

SOURCE_SHA = "a" * 40


def _build_export(tmp_path: Path) -> Path:
    """Construct a minimal, self-consistent export archive."""
    export = tmp_path / "export"
    api = export / "apps" / "api"
    signer = export / "services" / "purp-lighter-signer"

    # API app tree (+ the canonical artifact_hash module copied from this repo).
    (api / "app").mkdir(parents=True)
    (api / "app" / "one.py").write_text("ONE = 1\n", encoding="utf-8")
    ops = api / "app" / "ops"
    ops.mkdir(parents=True)
    (ops / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy2(
        _REPO_ROOT / "apps" / "api" / "app" / "ops" / "artifact_hash.py",
        ops / "artifact_hash.py",
    )

    # A single alembic head.
    versions = api / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "0001_init.py").write_text(
        'revision = "0001_init"\ndown_revision = None\n', encoding="utf-8"
    )

    # Signer app tree.
    (signer / "app").mkdir(parents=True)
    (signer / "app" / "main_stub.py").write_text("SIGNER = True\n", encoding="utf-8")

    # Scanner copied into the export so it is scanned from within the archive.
    (export / "scripts").mkdir(parents=True)
    shutil.copy2(
        _REPO_ROOT / "scripts" / "scan_active_no_paper.py",
        export / "scripts" / "scan_active_no_paper.py",
    )
    return export


def test_generate_and_check_roundtrip(tmp_path, capsys):
    export = _build_export(tmp_path)
    rc = mod.main(["--source-sha", SOURCE_SHA, "--export-dir", str(export)])
    assert rc == 0

    api_info = json.loads((export / "apps" / "api" / "build_info.json").read_text())
    signer_info = json.loads(
        (export / "services" / "purp-lighter-signer" / "build_info.json").read_text()
    )

    assert api_info["schema"] == "purp-build-info/v1"
    assert api_info["source_git_sha"] == SOURCE_SHA
    assert api_info["service_root"] == "apps/api"
    assert api_info["no_paper_active_violations"] == 0
    assert api_info["no_paper_files_scanned"] > 0
    assert api_info["migration_head"] == "0001_init"
    assert len(api_info["tree_sha256"]) == 64
    # Signer: no migration head, distinct tree, same source sha + scan facts.
    assert signer_info["migration_head"] is None
    assert signer_info["service_root"] == "services/purp-lighter-signer"
    assert signer_info["tree_sha256"] != api_info["tree_sha256"]
    assert signer_info["source_git_sha"] == SOURCE_SHA

    # --check verifies the freshly generated archive.
    assert mod.main(["--check", "--export-dir", str(export)]) == 0


def test_check_fails_after_corruption(tmp_path):
    export = _build_export(tmp_path)
    assert mod.main(["--source-sha", SOURCE_SHA, "--export-dir", str(export)]) == 0

    # Corrupt an app source file AFTER attestation -> recompute must disagree.
    (export / "apps" / "api" / "app" / "one.py").write_text("ONE = 999\n", encoding="utf-8")
    assert mod.main(["--check", "--export-dir", str(export)]) == 1


def test_bad_source_sha_exits_two(tmp_path):
    export = _build_export(tmp_path)
    assert mod.main(["--source-sha", "not-a-sha", "--export-dir", str(export)]) == 2


def test_multiple_alembic_heads_fail(tmp_path):
    export = _build_export(tmp_path)
    versions = export / "apps" / "api" / "alembic" / "versions"
    # A second, unrelated base revision -> two heads -> ambiguous target.
    (versions / "0002_other.py").write_text(
        'revision = "0002_other"\ndown_revision = None\n', encoding="utf-8"
    )
    assert mod.main(["--source-sha", SOURCE_SHA, "--export-dir", str(export)]) == 1


def test_migration_head_follows_chain(tmp_path):
    export = _build_export(tmp_path)
    versions = export / "apps" / "api" / "alembic" / "versions"
    (versions / "0002_next.py").write_text(
        'revision = "0002_next"\ndown_revision = "0001_init"\n', encoding="utf-8"
    )
    assert mod.main(["--source-sha", SOURCE_SHA, "--export-dir", str(export)]) == 0
    api_info = json.loads((export / "apps" / "api" / "build_info.json").read_text())
    assert api_info["migration_head"] == "0002_next"


def test_migration_head_parses_annotated_revisions_real_repo():
    """Regression: PEP 526-annotated markers (``revision: str = ...``,
    ``down_revision: Union[str, None] = ...``) must parse. With the old
    regexes the two newest migrations silently fell out of the graph and the
    computed head was the WRONG ancestor ``live14privyauth01``. Also covers
    merge revisions (tuple ``down_revision``): the attestation parser must agree
    with alembic's own authoritative single head rather than a hardcoded id."""
    head = mod._find_migration_head(_REPO_ROOT / "apps" / "api")
    # Derive the authoritative head from alembic itself (no hardcoded revision).
    import sys

    apps_api = _REPO_ROOT / "apps" / "api"
    sys.path.insert(0, str(apps_api))
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config()
        cfg.set_main_option("script_location", str(apps_api / "alembic"))
        expected_heads = ScriptDirectory.from_config(cfg).get_heads()
    finally:
        sys.path.remove(str(apps_api))
    assert len(expected_heads) == 1, expected_heads
    assert head == expected_heads[0]


def test_unparseable_revision_file_fails_closed(tmp_path):
    api = tmp_path / "apps" / "api"
    versions = api / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "a.py").write_text('revision = "r1"\ndown_revision = None\n')
    (versions / "b.py").write_text('# a version file with no parseable marker\n')
    with pytest.raises(mod.AttestationError, match="cannot parse revision"):
        mod._find_migration_head(api)
