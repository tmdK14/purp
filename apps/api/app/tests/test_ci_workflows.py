"""Phase 6 WS5: the backend CI workflow parses and its authored-not-executed
deploy job can never run in normal CI.

Only the backend repo's workflow is reachable from this suite; the frontend and
agent-kit workflows live in separate repos and are parse-validated out-of-band
(recorded in the WS5 verification doc). This is a SYNTAX-VALIDATED check:
parsing a workflow proves structure, NOT that GitHub Actions ever executed it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

_REPO_ROOT = Path(__file__).resolve().parents[4]
_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "contracts.yml"


def _load():
    assert _WORKFLOW.exists(), f"missing workflow: {_WORKFLOW}"
    return yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))


def test_backend_workflow_parses_and_keeps_verify_job():
    data = _load()
    jobs = data.get("jobs", {})
    assert "verify" in jobs, "the existing verify job must remain"


def test_deploy_job_is_guarded_and_never_auto_runs():
    jobs = _load()["jobs"]
    assert "deploy" in jobs, "WS5 deploy job must be authored"
    deploy = jobs["deploy"]
    guard = deploy.get("if", "")
    # The repo variable PURP_ENABLE_DEPLOY does not exist, so this guard is
    # always false -> the deploy job can never run in normal CI.
    assert "PURP_ENABLE_DEPLOY" in guard, f"deploy job not guarded: {guard!r}"
    assert deploy.get("needs") == "verify", "deploy must gate on verify passing"


def test_deploy_job_stores_no_literal_secrets():
    # Every credential must be a ${{ secrets.* }} placeholder, never a literal.
    text = _WORKFLOW.read_text(encoding="utf-8")
    deploy_idx = text.index("deploy:")
    deploy_section = text[deploy_idx:]
    for token in ("RAILWAY_TOKEN", "CLOUDFLARE_API_TOKEN", "NPM_TOKEN"):
        if token in deploy_section:
            # If a token name appears, it must be inside a secrets reference.
            for line in deploy_section.splitlines():
                if token in line:
                    assert "secrets." in line, f"literal credential? {line!r}"
