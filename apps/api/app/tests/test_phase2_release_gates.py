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
AGENT_KIT_REVISION = "cb23379efdf7ac3ac4e284efe872af4842244a1d"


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
