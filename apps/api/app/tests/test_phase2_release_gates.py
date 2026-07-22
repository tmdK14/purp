from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github" / "workflows" / "contracts.yml"
POSTGRES_GATE = Path(__file__).with_name("postgres_release_gate.py")
LIVE_SDK_GATE = ROOT / "scripts" / "verify_live_sdk.py"
AGENT_KIT_REVISION = "4ad2bde9e4555e917126775860f3c6a15dd1a6c0"


def test_backend_ci_runs_migrations_contracts_and_full_tests_on_postgresql():
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "postgres:" in workflow
    assert "image: postgres:16" in workflow
    assert "pg_isready" in workflow
    assert "PURP_DATABASE_URL:" in workflow
    assert "PURP_TEST_POSTGRES_DSN:" in workflow
    assert "python -m alembic upgrade head" in workflow
    assert "python -m alembic check" in workflow
    assert "python scripts/export_openapi.py --check" in workflow
    assert "python -m pytest app/tests/postgres_release_gate.py -q" in workflow
    assert "python -m pytest -q" in workflow


def test_backend_ci_executes_live_sdk_against_an_immutable_agent_kit_checkout():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["verify"]["steps"]
    checkout = next(
        step
        for step in steps
        if step.get("uses") == "actions/checkout@v4"
        and step.get("with", {}).get("repository") == "tmdK14/purp-agent-kit"
    )

    assert checkout["with"]["ref"] == AGENT_KIT_REVISION
    assert checkout["with"]["path"] == "purp-agent-kit"
    node = next(step for step in steps if step.get("uses") == "actions/setup-node@v4")
    assert node["with"]["node-version"] == 20
    assert node["with"]["cache"] == "npm"
    assert node["with"]["cache-dependency-path"] == "purp-agent-kit/package-lock.json"
    live = next(step for step in steps if step.get("name") == "Exercise packed SDK live gate")
    assert live["working-directory"] == "."
    assert "python scripts/verify_live_sdk.py" in live["run"]
    assert '--agent-kit "${{ github.workspace }}/purp-agent-kit"' in live["run"]
    assert f"--expected-agent-kit-revision {AGENT_KIT_REVISION}" in live["run"]


def test_postgresql_race_gate_requires_a_real_service_instead_of_skipping():
    gate = POSTGRES_GATE.read_text(encoding="utf-8")

    assert 'os.environ["PURP_TEST_POSTGRES_DSN"]' in gate
    assert 'dialect.name == "postgresql"' in gate
    assert 'MIGRATION_HEAD = "74ac0c85427e"' in gate
    assert "readiness:write" not in gate
    assert "pytest.skip" not in gate


def test_live_sdk_gate_uses_packed_artifacts_real_uvicorn_and_ephemeral_key_handoff():
    gate = LIVE_SDK_GATE.read_text(encoding="utf-8")

    assert '"pack"' in gate
    assert "sys.path.insert(0, str(API_ROOT))" in gate
    assert "@purp/sdk" in gate
    assert "uvicorn.Server" in gate
    assert "127.0.0.1" in gate
    assert "PURP_AGENT_API_KEY" in gate
    assert "X-Purp-Readiness-Run" in gate
    assert '"decision_write"' in gate
    assert '"authentication"' in gate
    assert 'validated["readinessStatus"]' in gate
    assert "timeout=30" in gate
    assert "IDEMPOTENCY_CONFLICT" in gate
    assert "engine.dispose()" in gate
    assert "print(credential" not in gate
    assert "pytest.skip" not in gate
