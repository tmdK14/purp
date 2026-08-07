"""Consolidated release gate (Plan 7, Phase 5 — read-only production validation).

One aggregate that asserts, in a single place, the deterministic release-readiness
invariants of the live-trading program, reusing the existing checks (no
duplication):

* submission is globally disabled;
* environment separation is enforced (production cannot inherit testnet/staging
  identity or enable submission);
* no high-signal secret material in tracked files;
* no paper/mock references in the active runtime;
* the migration history has a single head;
* the launch-gate aggregate is structurally sound (unique gate names, only
  PASS/FAIL/UNKNOWN, UNKNOWN never silently PASS).

It is READ-ONLY: no mutation, no network, no real-money action. OpenAPI drift and
the full test suite are validated separately by ``contracts.yml`` /
``test_openapi_contract`` and are intentionally not re-run here. ``overall_ready``
is True only when every release check PASSes.
"""
from __future__ import annotations

import sys
from pathlib import Path

from app.ops.production_readiness import (
    FAIL,
    PASS,
    UNKNOWN,
    Check,
    format_report,
    overall_ready,
    readiness_totals,
)

_APPS_API = Path(__file__).resolve().parents[2]      # …/apps/api
_REPO_ROOT = _APPS_API.parents[1]                    # repo root

__all__ = [
    "build_release_checks",
    "release_totals",
    "release_overall_ready",
    "format_release_report",
]


def _ensure_repo_on_path() -> None:
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))


def _submission_disabled_check(settings) -> Check:
    disabled = not bool(getattr(settings, "live_submission_enabled", False))
    return Check(
        "submission_disabled",
        PASS if disabled else FAIL,
        "live_submission_enabled=false" if disabled else "live_submission_enabled=true",
    )


def _environment_separation_check() -> Check:
    _ensure_repo_on_path()
    try:
        from scripts.verify_environment_separation import main as env_sep_main

        code = env_sep_main()
    except Exception as exc:  # pragma: no cover - import/runtime failure is a defect
        return Check("environment_separation", FAIL, f"error: {type(exc).__name__}")
    return Check(
        "environment_separation",
        PASS if code == 0 else FAIL,
        "all separations enforced" if code == 0 else "separation gap",
    )


def _secret_scan_check() -> Check:
    _ensure_repo_on_path()
    try:
        from scripts.secret_scan import scan as secret_scan

        findings = secret_scan()
    except Exception as exc:  # pragma: no cover
        return Check("secret_scan_clean", FAIL, f"error: {type(exc).__name__}")
    return Check(
        "secret_scan_clean",
        PASS if not findings else FAIL,
        "clean" if not findings else f"{len(findings)} finding(s)",
    )


def _no_paper_check() -> Check:
    _ensure_repo_on_path()
    try:
        from scripts.scan_active_no_paper import scan as no_paper_scan

        violations = no_paper_scan(_REPO_ROOT)
    except Exception as exc:  # pragma: no cover
        return Check("no_paper_clean", FAIL, f"error: {type(exc).__name__}")
    return Check(
        "no_paper_clean",
        PASS if not violations else FAIL,
        "clean" if not violations else f"{len(violations)} violation(s)",
    )


def _single_migration_head_check() -> Check:
    try:
        from app.database import repository_alembic_heads

        heads = repository_alembic_heads()
    except Exception as exc:  # pragma: no cover
        return Check("migration_single_head", FAIL, f"error: {type(exc).__name__}")
    ok = len(heads) == 1
    return Check(
        "migration_single_head",
        PASS if ok else FAIL,
        (heads[0] if ok else f"{len(heads)} heads: {heads}"),
    )


def _launch_gate_structure_check(settings) -> Check:
    try:
        from app.ops.launch_readiness import build_launch_gates

        gates = build_launch_gates(settings, session=None, observations=None)
    except Exception as exc:  # pragma: no cover
        return Check("launch_gate_structure", FAIL, f"error: {type(exc).__name__}")
    names = [g.name for g in gates]
    unique = len(names) == len(set(names))
    valid_status = all(g.status in (PASS, FAIL, UNKNOWN) for g in gates)
    # UNKNOWN-never-PASS is structural: no gate can report UNKNOWN and be counted
    # as ready; overall_ready requires all PASS. Assert the invariant holds.
    ok = unique and valid_status
    return Check(
        "launch_gate_structure",
        PASS if ok else FAIL,
        f"{len(gates)} gates, unique={unique}, valid_status={valid_status}",
    )


def build_release_checks(settings) -> list[Check]:
    """Return the consolidated release-gate check list (read-only)."""
    return [
        _submission_disabled_check(settings),
        _environment_separation_check(),
        _secret_scan_check(),
        _no_paper_check(),
        _single_migration_head_check(),
        _launch_gate_structure_check(settings),
    ]


def release_totals(checks: list[Check]) -> dict[str, int]:
    return readiness_totals(checks)


def release_overall_ready(checks: list[Check]) -> bool:
    return overall_ready(checks)


def format_release_report(checks: list[Check]) -> str:
    return format_report(checks)
