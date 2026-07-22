from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / ".github" / "workflows" / "contracts.yml"
POSTGRES_GATE = Path(__file__).with_name("postgres_release_gate.py")
REDIS_GATE = Path(__file__).with_name("redis_release_gate.py")
LIVE_SDK_GATE = ROOT / "scripts" / "verify_live_sdk.py"
AGENT_KIT_REVISION = "359275c109dfc8c44c4b9eb0c6977a2f632dbec4"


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


def _import_gate(name: str, path: Path):
    """Import a gate module by path so its import-time contract is executed."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("name", "path", "variable"),
    [
        ("postgres_release_gate", POSTGRES_GATE, "PURP_TEST_POSTGRES_DSN"),
        ("redis_release_gate", REDIS_GATE, "PURP_TEST_REDIS_URL"),
    ],
)
def test_service_gates_fail_closed_when_their_service_is_not_configured(
    name, path, variable, monkeypatch
):
    """Importing a gate without its service must error, never skip.

    A skipped gate reports green, which is how an unexecuted release check
    silently becomes 'passing'. This executes the module rather than grepping
    it, so deleting the os.environ lookup fails here.
    """
    monkeypatch.delenv(variable, raising=False)

    with pytest.raises(KeyError) as excinfo:
        _import_gate(name, path)

    assert variable in str(excinfo.value)


@pytest.mark.parametrize(
    ("path", "required"),
    [
        (
            POSTGRES_GATE,
            {
                "test_postgresql_concurrent_deployment_creation_leaves_one_active_runtime",
                "test_postgresql_pause_and_heartbeat_race_cannot_restore_owner_paused_authority",
            },
        ),
        (
            REDIS_GATE,
            {
                "test_real_redis_state_is_shared_across_limiter_instances",
                "test_required_redis_outage_fails_closed",
            },
        ),
    ],
)
def test_service_gates_still_declare_their_required_distributed_proofs(path, required):
    """These are the only distributed proofs of supersession, pause and Redis.

    Asserted as a set of collected test names rather than as source substrings,
    so deleting one fails here instead of silently shrinking release coverage.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    declared = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }

    assert required <= declared, f"missing gate tests: {sorted(required - declared)}"


@pytest.mark.parametrize(
    ("name", "path"),
    [("postgres_release_gate", POSTGRES_GATE), ("redis_release_gate", REDIS_GATE)],
)
def test_service_gates_declare_no_skip_path(name, path):
    """No gate may contain a skip marker that would let it self-disable."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    attributes = {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }

    assert "skip" not in attributes
    assert "skipif" not in attributes


def test_live_sdk_gate_requires_all_ten_attestations_as_data():
    """The required set is asserted as a value, not as source text."""
    gate = _import_gate("verify_live_sdk", LIVE_SDK_GATE)

    assert gate.REQUIRED_ATTESTATIONS == {
        "authentication",
        "heartbeat",
        "context",
        "market_data",
        "risk_limits",
        "decision_write",
        "log_write",
        "intent_schema",
        "invalid_market",
        "duplicate_idempotency",
    }
    # The partial set is a positive control for the legacy probe only; it must
    # never be mistaken for the release requirement.
    assert gate.LEGACY_SDK_ATTESTATIONS < gate.REQUIRED_ATTESTATIONS
    assert len(gate.LEGACY_SDK_ATTESTATIONS) == 3


def test_live_sdk_gate_requires_an_expected_revision(tmp_path):
    """Omitting the revision must not silently skip revision + cleanliness checks."""
    import subprocess

    gate = _import_gate("verify_live_sdk", LIVE_SDK_GATE)
    kit = tmp_path / "kit"
    kit.mkdir()
    subprocess.run(("git", "init", "-q"), cwd=kit, check=True, capture_output=True)
    subprocess.run(("git", "config", "user.email", "gate@test.invalid"), cwd=kit, check=True, capture_output=True)
    subprocess.run(("git", "config", "user.name", "gate"), cwd=kit, check=True, capture_output=True)
    (kit / "package.json").write_text('{"name":"kit"}', encoding="utf-8")
    subprocess.run(("git", "add", "-A"), cwd=kit, check=True, capture_output=True)
    subprocess.run(("git", "commit", "-q", "-m", "seed"), cwd=kit, check=True, capture_output=True)

    # A clean tree at an unspecified revision must still be refused: the gate
    # cannot establish which SDK it packed without a pinned revision.
    with pytest.raises(RuntimeError):
        gate._validate_agent_kit_revision(kit, None)


def test_live_sdk_gate_argument_parser_requires_the_revision():
    """The CLI must not accept a run without --expected-agent-kit-revision."""
    import argparse

    gate = _import_gate("verify_live_sdk", LIVE_SDK_GATE)
    parser = gate._build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--agent-kit", "."])


def test_live_sdk_gate_rejects_a_dirty_agent_kit_worktree(tmp_path):
    """The gate packs the working tree, so a clean HEAD alone proves nothing."""
    import subprocess

    gate = _import_gate("verify_live_sdk", LIVE_SDK_GATE)
    kit = tmp_path / "kit"
    kit.mkdir()
    run = lambda *args: subprocess.run(  # noqa: E731
        args, cwd=kit, check=True, capture_output=True
    )
    run("git", "init", "-q")
    run("git", "config", "user.email", "gate@test.invalid")
    run("git", "config", "user.name", "gate")
    (kit / "package.json").write_text('{"name":"kit"}', encoding="utf-8")
    run("git", "add", "-A")
    run("git", "commit", "-q", "-m", "seed")
    head = subprocess.run(
        ("git", "rev-parse", "HEAD"), cwd=kit, check=True, capture_output=True, text=True
    ).stdout.strip()

    # Clean tree at the pinned revision: accepted.
    gate._validate_agent_kit_revision(kit, head)

    # Same commit, uncommitted edit: must be refused.
    (kit / "package.json").write_text('{"name":"kit","x":1}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="dirty"):
        gate._validate_agent_kit_revision(kit, head)


@pytest.mark.parametrize(
    "revision",
    [
        "68b673b",
        "68B673B4CD6504151C1C84CE9E9F9F6DE9E15B10",
        "not-a-sha",
        "",
        "z" * 40,
    ],
)
def test_live_sdk_gate_rejects_non_immutable_agent_kit_revisions(revision):
    """The pin must be a full lowercase SHA-1 so CI cannot drift to a branch."""
    gate = _import_gate("verify_live_sdk", LIVE_SDK_GATE)

    with pytest.raises(RuntimeError):
        gate._validate_agent_kit_revision(Path("."), revision)
