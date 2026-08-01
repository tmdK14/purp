"""Repository-wide credential-boundary release gate (Plan 2).

Proves the new API and workers cannot read venue private-key environment
variables or construct a venue signer directly. The only code permitted to
contain the legacy env-var credential operations is the frozen System B donor
set, which is UNMOUNTED and scheduled for deletion in the final Plan 2
retirement commit; this gate names that quarantine explicitly so it shrinks to
empty (and this test tightens) once System B is removed.
"""
from __future__ import annotations

import pathlib
import re

import pytest

APP_ROOT = pathlib.Path(__file__).resolve().parents[2]  # apps/api/app

# System B was deleted in the Plan 2 retirement commit, so the quarantine is
# now empty: NO runtime file may contain a venue private-key credential
# operation. ``test_system_b_files_are_deleted`` pins the removal.
SYSTEM_B_QUARANTINE: set[str] = set()

SYSTEM_B_FILES = (
    "services/execution.py",
    "services/reconciliation.py",
    "services/agent_live.py",
    "jobs/execution_reconciliation.py",
    "api/routes_execution.py",
)


def test_system_b_files_are_deleted() -> None:
    still_present = [f for f in SYSTEM_B_FILES if (APP_ROOT / f).exists()]
    assert still_present == [], f"System B donor files still present: {still_present}"

# Dangerous *operations* (not mere nouns, so redaction patterns and docstrings
# that merely mention "private key" do not false-positive).
FORBIDDEN_OPERATIONS: tuple[tuple[str, str], ...] = (
    (r"\bSignerClient\s*\(", "constructs a venue SignerClient"),
    (r"api_private_keys", "passes raw api_private_keys"),
    (r"os\.getenv\s*\(\s*[A-Za-z_][\w.]*\.key_ref", "reads a private key from an env var"),
    (r"PURP_EXECUTION_KEY", "references a PURP_EXECUTION_KEY env var"),
    (r"\.key_ref\b", "accesses the env-var-name credential column"),
)


def _runtime_files() -> list[pathlib.Path]:
    files = []
    for path in APP_ROOT.rglob("*.py"):
        rel = path.relative_to(APP_ROOT).as_posix()
        if rel.startswith("tests/"):
            continue
        files.append(path)
    return files


@pytest.mark.parametrize("pattern,description", FORBIDDEN_OPERATIONS)
def test_no_venue_private_key_operations_outside_quarantine(
    pattern: str, description: str
) -> None:
    regex = re.compile(pattern)
    offenders: list[str] = []
    for path in _runtime_files():
        rel = path.relative_to(APP_ROOT).as_posix()
        if rel in SYSTEM_B_QUARANTINE:
            continue
        if regex.search(path.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(rel)
    assert offenders == [], (
        f"code that {description} outside the System B quarantine: {offenders}"
    )


def test_new_venue_and_signer_packages_read_no_environment() -> None:
    """The new venue/signer packages must use settings/ports, never os.environ."""
    env_op = re.compile(r"os\.(getenv|environ)")
    offenders: list[str] = []
    for sub in ("venues", "signer"):
        for path in (APP_ROOT / sub).rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            # Skip pure docstring mentions (no call paren / no subscript).
            for match in env_op.finditer(text):
                tail = text[match.end():match.end() + 2]
                if tail.startswith("(") or tail.startswith("["):
                    offenders.append(path.relative_to(APP_ROOT).as_posix())
                    break
    assert offenders == [], (
        f"venue/signer packages read the environment directly: {offenders}"
    )


def test_system_b_is_unreachable_from_entrypoints() -> None:
    """main.py and start_worker.py must not import the frozen System B modules."""
    system_b_modules = (
        "services.execution",
        "services.reconciliation",
        "services.agent_live",
        "jobs.execution_reconciliation",
        "api.routes_execution",
        "api import routes_execution",
        "routes_execution",
    )
    entrypoints = [APP_ROOT / "main.py", APP_ROOT.parent / "start_worker.py"]
    offenders: list[str] = []
    for entry in entrypoints:
        if not entry.exists():
            continue
        text = entry.read_text(encoding="utf-8", errors="ignore")
        for module in system_b_modules:
            # Only flag actual import lines, not comments.
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if module in stripped and ("import" in stripped):
                    offenders.append(f"{entry.name}: {stripped}")
    assert offenders == [], f"entrypoint imports System B: {offenders}"
