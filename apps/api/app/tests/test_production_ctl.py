"""Plan 7 — production operator CLI: gating + plan-only clear + no secrets."""
from __future__ import annotations

import json

import importlib

ctl = importlib.import_module("scripts.production_ctl")


def test_readiness_runs_and_reports(capsys):
    rc = ctl.main(["production-readiness"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "RESULT:" in out


def test_stop_status_is_json(capsys):
    rc = ctl.main(["production-emergency-stop-status"])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["kind"] == "production_emergency_stop"
    assert payload["action"] == "status"


def test_activate_refused_without_approval():
    assert ctl.main(["activate-production-emergency-stop"]) == 2


def test_activate_refused_with_wrong_phrase():
    assert ctl.main([
        "activate-production-emergency-stop", "--approve",
        "--confirm-phrase", "CONFIRM-TESTNET-STAGING",
    ]) == 2


def test_activate_emits_sanitized_audit(capsys):
    rc = ctl.main([
        "activate-production-emergency-stop", "--approve",
        "--confirm-phrase", "CONFIRM-PRODUCTION-MAINNET", "--actor", "op1",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["action"] == "activate"
    assert payload["actor"] == "op1"


def test_clear_plan_is_plan_only_with_hash(capsys):
    rc = ctl.main([
        "clear-production-emergency-stop-plan",
        "--confirm-phrase", "CONFIRM-PRODUCTION-MAINNET",
        "--idempotency-key", "clear-1",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    plan = json.loads(out)
    assert plan["mutation"] is False
    assert len(plan["prepared_command_hash"]) == 64  # sha256 hex
    assert plan["idempotency_key"] == "clear-1"
    assert plan["expires_at"] > 0


def test_clear_plan_refused_without_idempotency():
    assert ctl.main([
        "clear-production-emergency-stop-plan",
        "--confirm-phrase", "CONFIRM-PRODUCTION-MAINNET",
    ]) == 2
