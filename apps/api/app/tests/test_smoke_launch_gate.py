"""Release gate: the launch smoke test must pass.

Runs ``scripts/smoke_launch.py`` as an isolated SUBPROCESS (mirroring how
``test_live_sdk_release_gate.py`` isolates its child). The smoke script
reconfigures process-global state (``os.environ`` PURP_* vars, an Alembic
upgrade against a temp SQLite DB, and the process-global ``app.database.engine``)
which must NOT leak into the pytest process running the rest of the suite -- so
it is executed out-of-process and asserted on exit code + printed report. This
keeps the gate deterministic and contamination-free regardless of test ordering.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "smoke_launch.py"

EXPECTED_CHECK_NAMES = [
    "01_health",
    "02_health_venues",
    "03_openapi_matches_committed",
    "04_agent_created",
    "05_version_activated",
    "06_deployment",
    "07_runtime_credential",
    "08_capabilities",
    "09_context",
    "10_heartbeat",
    "11_trade_intent_execution_disabled",
    "12_idempotency_replay",
    "13_read_intent",
    "14_marketplace",
    "15_metrics_auth",
    "16_admin_no_escalation",
    "17_forbidden_capability",
    "18_release_flags",
    "19_credential_redaction",
]


@pytest.fixture(scope="module")
def smoke_result() -> subprocess.CompletedProcess:
    assert SCRIPT.exists(), f"missing smoke script: {SCRIPT}"
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )


def test_launch_smoke_gate_passes(smoke_result):
    assert smoke_result.returncode == 0, (
        "smoke script failed:\n" + smoke_result.stdout + "\n" + smoke_result.stderr
    )
    assert "19/19 checks passed" in smoke_result.stdout


def test_all_nineteen_checks_present_and_passed(smoke_result):
    out = smoke_result.stdout
    for name in EXPECTED_CHECK_NAMES:
        assert f"[PASS] {name}" in out, f"missing/failed check {name}\n{out}"


def test_launch_smoke_output_never_contains_the_credential(smoke_result):
    combined = smoke_result.stdout + smoke_result.stderr
    assert "purp_test_" not in combined
    assert "purp_live_" not in combined
