"""Tests for the active-code no-paper / no-simulation scan (Plan 6A gate).

The scan is the enforcement half of the paper-removal work: it must (1) pass on
the real tree, (2) catch a paper feature reintroduced into an enforced root,
(3) stay quiet for fail-closed guard / removal-marker prose, and (4) honor the
allowlist. These tests exercise the module's pure helpers plus a real run.
"""
from __future__ import annotations

import sys
from pathlib import Path

# Make the script importable regardless of the pytest working directory.
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import scan_active_no_paper as mod  # noqa: E402


def test_real_tree_is_clean():
    """The gate must pass on the current tree (exit 0, no violations)."""
    assert mod.scan() == []
    assert mod.main() == 0


def test_scan_report_counts_files_on_real_tree():
    violations, files_scanned = mod.scan_report()
    assert violations == []
    assert files_scanned > 0


def test_scan_delegates_to_scan_report():
    assert mod.scan() == mod.scan_report()[0]


def test_main_reports_files_scanned(capsys):
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "files scanned:" in out


def test_main_fails_closed_on_empty_scan(monkeypatch, capsys):
    # A scan that inspected zero files (wrong root) must fail closed.
    monkeypatch.setattr(mod, "scan_report", lambda *a, **k: ([], 0))
    monkeypatch.setattr(mod, "_reference_counts", lambda *a, **k: (0, 0))
    assert mod.main() == 1
    assert "no files scanned" in capsys.readouterr().err


def test_scan_report_empty_root_returns_zero(tmp_path):
    violations, files_scanned = mod.scan_report(tmp_path)
    assert violations == []
    assert files_scanned == 0


def test_detects_paper_feature_reintroduction():
    feats = [
        'deployment.mode = "paper"',
        'balance = fetch_paper_balance(vault)',
        'return {"paper_nav": nav}',
        'PAPER_USDC = "0xdead"',
        'order = simulated_fill(intent)',
        'pnl = synthetic_pnl(position)',
        'result = fallback_execution(order)',
        'mode = "shadow"',
        'forward_paper_test()',
    ]
    for line in feats:
        hits = mod.find_violations(line, Path("apps/api/app/jobs/x.py"))
        assert hits, f"expected a violation for: {line!r}"


def test_guard_and_removal_prose_is_not_flagged():
    guarded = [
        "no live execution adapter is wired; refusing to simulate a fill",
        "none of them is a simulated fill",
        "it never simulates a submission or a fill",
        "# the paper-vault snapshot estate was archived and must not return",
        "// removed with the legacy paper-trading surface; do not reintroduce",
        "the paper/shadow trading estate is retained for audit but must never take",
    ]
    for line in guarded:
        hits = mod.find_violations(line, Path("apps/api/app/jobs/x.py"))
        assert hits == [], f"guard/removal prose wrongly flagged: {line!r}"


def test_benign_tokens_do_not_match():
    benign = [
        'import { Paperclip } from "lucide-react";',
        "transition: box-shadow 0.15s ease;",
        'className="shadow-[inset_0_-1px_0]"',
        "boxShadow: '0 4px 16px rgba(0,0,0,0.4)',",
        "run a simulation server-side to generate the model output",
    ]
    for line in benign:
        hits = mod.find_violations(line, Path("apps/app/components/x.tsx"))
        assert hits == [], f"benign token wrongly flagged: {line!r}"


def test_allowlist_paths():
    allowed = [
        Path("apps/api/alembic/versions/0007_paper_vaults.py"),
        Path("docs/live-trading/plan6a-paper-removal-inventory.md"),
        Path("apps/api/app/tests/trading/test_no_simulation_runtime.py"),
        Path("apps/api/app/tests/trading/test_phase11_live_guards.py"),
        Path("apps/api/app/tests/test_config_deprecations.py"),
        Path("apps/api/app/tests/test_phase4_paper_balances.py"),
        Path("scripts/scan-no-paper.mjs"),
        Path("scripts/scan_active_no_paper.py"),
        Path("apps/web/lib/api.test.ts"),
    ]
    for path in allowed:
        assert mod.is_allowlisted(path), f"expected allowlisted: {path}"


def test_non_allowlisted_active_paths():
    for path in (
        Path("apps/api/app/jobs/vault_accounting.py"),
        Path("apps/api/app/venues/lighter/gateway.py"),
        Path("apps/web/lib/api.ts"),
    ):
        assert not mod.is_allowlisted(path), f"should be scanned: {path}"
