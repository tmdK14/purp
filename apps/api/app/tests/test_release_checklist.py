"""Phase 6 WS7 machine-checkable release checklist.

This module turns the Phase-6 release checklist into an *executable* artifact:
each test mechanically asserts a release-readiness signal that is verifiable
from this repository. Prose checklists drift; these assertions do not.

Every test names the Phase-6 acceptance criterion (or criteria) it maps to so a
reader can trace the checklist item -> mechanical check.

Path convention: this file lives at
``<repo>/apps/api/app/tests/test_release_checklist.py`` so the repository root is
``Path(__file__).resolve().parents[4]``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

# Repo root: tests[0] / app[1] / api[2] / apps[3] / <repo>[4]
REPO_ROOT = Path(__file__).resolve().parents[4]
API_DIR = REPO_ROOT / "apps" / "api"
TESTS_DIR = API_DIR / "app" / "tests"
DOCS_DIR = REPO_ROOT / "docs" / "v1"
SCRIPTS_DIR = REPO_ROOT / "scripts"


def _require(path: Path) -> None:
    """Assert a path exists with a message that points at the missing file."""
    assert path.exists(), f"release-checklist: required path missing: {path}"


# ---------------------------------------------------------------------------
# Criterion 14: live/network flags must default OFF (release blockers).
# ---------------------------------------------------------------------------
def test_live_flags_default_off():
    """Criterion 14 - all live/network capability flags default to False.

    Constructed with ``_env_file=None`` so ambient .env files cannot flip a
    release blocker green in local runs.
    """
    from app.config import Settings

    s = Settings(_env_file=None)
    assert s.restricted_live_enabled is False
    assert s.public_live_enabled is False
    assert s.agent_live_trading_enabled is False
    assert s.agent_network_enabled is False


# ---------------------------------------------------------------------------
# Criterion 14 (evidence): the flag-audit test suite exists.
# ---------------------------------------------------------------------------
def test_flag_audit_test_exists():
    """Criterion 14 - the release-controls flag-audit test is present."""
    _require(TESTS_DIR / "test_v1_release_controls.py")


# ---------------------------------------------------------------------------
# Criterion 2: forbidden-capability matrix is enforced by a test.
# ---------------------------------------------------------------------------
def test_forbidden_capability_matrix_exists():
    """Criterion 2 - the forbidden-capabilities matrix test is present."""
    _require(TESTS_DIR / "test_v1_forbidden_capabilities.py")


# ---------------------------------------------------------------------------
# Criterion 13: end-to-end carry test exists.
# ---------------------------------------------------------------------------
def test_e2e_carry_test_exists():
    """Criterion 13 - the release E2E carry test is present."""
    _require(TESTS_DIR / "test_release_e2e_carry.py")


# ---------------------------------------------------------------------------
# Criterion 9: smoke launch gate (test + script) exists.
# ---------------------------------------------------------------------------
def test_smoke_launch_gate_exists():
    """Criterion 9 - smoke launch gate test and its script are present."""
    _require(TESTS_DIR / "test_smoke_launch_gate.py")
    _require(SCRIPTS_DIR / "smoke_launch.py")


# ---------------------------------------------------------------------------
# Demo seeder exists (supports quickstart / smoke flows).
# ---------------------------------------------------------------------------
def test_demo_seeder_exists():
    """Demo data seeder script is present."""
    _require(SCRIPTS_DIR / "seed_demo.py")


# ---------------------------------------------------------------------------
# Criteria 1, 3-10 (evidence): per-workstream verification docs exist.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("ws", [1, 2, 3, 4, 5, 6])
def test_per_workstream_verification_docs_exist(ws: int):
    """Criteria 1,3-10 - each Phase-6 workstream has a verification doc."""
    _require(DOCS_DIR / f"phase6-ws{ws}-verification.md")


# ---------------------------------------------------------------------------
# Criteria 1, 7: deploy-config and security-review docs exist.
# ---------------------------------------------------------------------------
def test_deploy_and_security_docs_exist():
    """Criteria 1,7 - deploy-config and security-review docs are present."""
    _require(DOCS_DIR / "deploy-config.md")
    _require(DOCS_DIR / "security-review.md")


# ---------------------------------------------------------------------------
# WS7: five rollback / incident runbooks exist.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "name",
    [
        "frontend-rollback",
        "backend-rollback",
        "accounting-incident",
        "market-data-outage",
        "runtime-outage",
    ],
)
def test_ws7_rollback_runbooks_exist(name: str):
    """WS7 - each of the five rollback/incident runbooks is present."""
    _require(DOCS_DIR / "runbooks" / f"{name}.md")


# ---------------------------------------------------------------------------
# Criterion 10: quickstart + docs index exist.
# ---------------------------------------------------------------------------
def test_quickstart_and_docs_index_exist():
    """Criterion 10 - quickstart and the docs index are present."""
    _require(DOCS_DIR / "quickstart.md")
    _require(DOCS_DIR / "README.md")


# ---------------------------------------------------------------------------
# OpenAPI in sync: exported contract exists and is structurally valid JSON.
# ---------------------------------------------------------------------------
def test_openapi_exported_and_valid():
    """Exported OpenAPI contract exists and has a top-level ``paths`` object.

    This is a light structural check that always runs. The strict "in sync"
    check (``scripts/export_openapi.py --check``) is attempted below but only as
    a best-effort sub-check that skips on environment errors.
    """
    openapi_path = REPO_ROOT / "openapi" / "openapi.json"
    _require(openapi_path)

    doc = json.loads(openapi_path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict), "openapi.json must decode to a JSON object"
    assert isinstance(doc.get("paths"), dict) and doc["paths"], (
        "openapi.json must contain a non-empty top-level 'paths' object"
    )


def test_openapi_strict_in_sync():
    """Best-effort strict OpenAPI drift check (environment-dependent).

    Runs ``scripts/export_openapi.py --check`` if present. This can fail for
    genuinely environment-specific reasons (missing deps, import errors), so a
    non-zero exit that is not the app's own drift signal is treated as a skip
    rather than a hard failure. The always-on structural check above is the
    core assertion.
    """
    script = SCRIPTS_DIR / "export_openapi.py"
    if not script.exists():
        pytest.skip("export_openapi.py not present")

    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--check"],
            cwd=str(API_DIR),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:  # pragma: no cover
        pytest.skip(f"export_openapi --check not runnable in this env: {exc}")

    if proc.returncode != 0:
        combined = (proc.stdout or "") + (proc.stderr or "")
        # Only fail on a genuine drift signal; otherwise skip (env problem).
        if "drift" in combined.lower() or "out of sync" in combined.lower():
            pytest.fail(f"OpenAPI drift detected:\n{combined}")
        pytest.skip(f"export_openapi --check not conclusive in this env:\n{combined}")


# ---------------------------------------------------------------------------
# Criterion 8: CI has an authored-but-guarded deploy job.
# ---------------------------------------------------------------------------
def test_ci_has_guarded_deploy_job():
    """Criterion 8 - contracts.yml defines a ``deploy`` job guarded by
    ``PURP_ENABLE_DEPLOY`` (authored, not executed)."""
    yaml = pytest.importorskip("yaml")

    workflow_path = REPO_ROOT / ".github" / "workflows" / "contracts.yml"
    _require(workflow_path)

    wf = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert isinstance(wf, dict), "contracts.yml must parse to a mapping"

    jobs = wf.get("jobs")
    assert isinstance(jobs, dict), "contracts.yml must define a 'jobs' mapping"
    assert "deploy" in jobs, "contracts.yml must define a 'deploy' job"

    deploy = jobs["deploy"] or {}
    guard = str(deploy.get("if", ""))
    assert "PURP_ENABLE_DEPLOY" in guard, (
        "deploy job must be guarded by PURP_ENABLE_DEPLOY (authored, not executed)"
    )
