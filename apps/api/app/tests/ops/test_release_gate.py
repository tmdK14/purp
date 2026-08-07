"""Plan 7 Phase 5 — consolidated release gate (read-only production validation).

These exercise :mod:`app.ops.release_gate` against the real repository and the
real :data:`app.config.settings`: the six release checks must all PASS on a clean
checkout, the aggregate verdict is READY, and the submission-disabled invariant is
authoritative (a settings object that enables submission fails the gate).
"""
from __future__ import annotations

import types

from app.config import settings
from app.ops.production_readiness import FAIL, PASS
from app.ops.release_gate import (
    build_release_checks,
    format_release_report,
    release_overall_ready,
    release_totals,
)

_EXPECTED_NAMES = {
    "submission_disabled",
    "environment_separation",
    "secret_scan_clean",
    "no_paper_clean",
    "migration_single_head",
    "launch_gate_structure",
}


def test_release_checks_all_pass_on_clean_repo():
    checks = build_release_checks(settings)
    assert len(checks) == 6
    names = {c.name for c in checks}
    assert names == _EXPECTED_NAMES
    # Every check must PASS on a clean checkout with default (disabled) settings.
    failing = [(c.name, c.status, c.reason) for c in checks if c.status != PASS]
    assert failing == [], f"unexpected non-PASS release checks: {failing}"
    assert release_overall_ready(checks) is True
    totals = release_totals(checks)
    assert totals[PASS] == 6


def test_each_expected_check_name_present():
    checks = build_release_checks(settings)
    names = [c.name for c in checks]
    for expected in _EXPECTED_NAMES:
        assert expected in names


def test_submission_enabled_fails_gate():
    # A settings object with submission enabled must fail submission_disabled and
    # make the overall verdict NOT-READY. Uses a throwaway SimpleNamespace so the
    # global settings is never mutated.
    hostile = types.SimpleNamespace(
        live_submission_enabled=True,
        environment="development",
        lighter_environment="testnet",
    )
    checks = build_release_checks(hostile)
    sub = next(c for c in checks if c.name == "submission_disabled")
    assert sub.status == FAIL
    assert release_overall_ready(checks) is False


def test_format_release_report_contains_result():
    report = format_release_report(build_release_checks(settings))
    assert isinstance(report, str)
    assert "RESULT:" in report
