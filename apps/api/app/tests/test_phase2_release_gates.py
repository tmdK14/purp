from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github" / "workflows" / "contracts.yml"
POSTGRES_GATE = Path(__file__).with_name("postgres_release_gate.py")
REDIS_GATE = Path(__file__).with_name("redis_release_gate.py")
LIVE_SDK_GATE = ROOT / "scripts" / "verify_live_sdk.py"
AGENT_KIT_REVISION = "68b673b4cd6504151c1c84ce9e9f9f6de9e15b10"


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
    assert "redis:" in workflow
    assert "image: redis:7" in workflow
    assert "PURP_TEST_REDIS_URL:" in workflow
    assert "python -m pytest app/tests/redis_release_gate.py -q" in workflow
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
    assert "test_postgresql_concurrent_deployment_creation_leaves_one_active_runtime" in gate
    assert "test_postgresql_pause_and_heartbeat_race_cannot_restore_owner_paused_authority" in gate


def test_redis_release_gate_requires_real_multiworker_state_and_fails_on_outage():
    gate = REDIS_GATE.read_text(encoding="utf-8")

    assert 'os.environ["PURP_TEST_REDIS_URL"]' in gate
    assert "test_real_redis_state_is_shared_across_limiter_instances" in gate
    assert "test_required_redis_outage_fails_closed" in gate
    assert "pytest.skip" not in gate


def test_live_sdk_gate_uses_packed_artifacts_real_uvicorn_and_ephemeral_key_handoff():
    gate = LIVE_SDK_GATE.read_text(encoding="utf-8")

    assert '"pack"' in gate
    assert "sys.path.insert(0, str(API_ROOT))" in gate
    assert "@purp/cli" in gate
    assert "uvicorn.Server" in gate
    assert "127.0.0.1" in gate
    assert "PURP_AGENT_API_KEY" in gate
    assert "X-Purp-Readiness-Run" in gate
    for test_name in (
        "authentication", "heartbeat", "context", "market_data", "risk_limits",
        "decision_write", "log_write", "intent_schema", "invalid_market",
        "duplicate_idempotency",
    ):
        assert f'"{test_name}"' in gate
    assert '"readinessStatus": run.status' in gate
    assert "timeout=30" in gate
    assert "IDEMPOTENCY_REPLAY" in gate
    assert "X-Purp-Agent-Version" in gate
    assert "X-Purp-Runtime-Version" in gate
    assert "invalid agent version" in gate
    assert "engine.dispose()" in gate
    assert "print(credential" not in gate
    assert "pytest.skip" not in gate
