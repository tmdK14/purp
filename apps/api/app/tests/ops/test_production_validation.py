"""Plan 7 — production validation invariants (read-only).

Cross-cutting invariants that guard the mainnet launch surface:

* the launch-gate aggregate is internally consistent (unique names, valid
  statuses, UNKNOWN only for explainable observation/DB-derived gates, and
  READY only when everything PASSes);
* the mainnet gate-code registry is well-formed and covers external gates;
* an externally verifiable gate can never be SATISFIED without evidence;
* the committed build-info attestation is a fail-closed placeholder;
* submission stays disabled by config invariant.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, create_engine

import app.models  # noqa: F401  register tables
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.config import Settings, settings, validate_production_config
from app.ops.launch_readiness import (
    _OBSERVED_GATES,
    build_launch_gates,
    launch_overall_ready,
)
from app.ops.production_readiness import FAIL, PASS, UNKNOWN, Check, overall_ready
from app.v1.live.readiness import (
    MAINNET_GATE_CODES,
    BlockerStatus,
    ReadinessState,
    aggregate_readiness,
)

_STATUSES = {PASS, FAIL, UNKNOWN}

# Production-readiness gates that legitimately become UNKNOWN when no observation
# is supplied (observation-driven or index/DB-derived), per
# app.ops.production_readiness.build_production_checks.
_OBSERVED_PROD_UNKNOWN = {
    "api_reachable",
    "market_metadata_fresh",
    "worker_healthy",
    "signer_reachable_private",
    "signer_public_domains_zero",
    "signer_tcp_proxies_zero",
    "signer_durable_custody",
    "account_index",
    "api_key_index",
    "production_signer_key",
    "registration_status",
    "collateral_balance",
    "unknown_commands",
    "unreconciled_orders",
    "build_provenance",
}

# Every gate name whose UNKNOWN status is explainable (never a silent PASS).
_ALLOWED_UNKNOWN = (
    _OBSERVED_PROD_UNKNOWN
    | {name for name, _ in _OBSERVED_GATES}
    | {"platform_risk_aggregate", "platform_exposure_threshold"}
)


# --- launch-gate internal consistency ----------------------------------------

def test_launch_gates_internal_consistency():
    gates = build_launch_gates(settings, session=None)
    names = [g.name for g in gates]
    # unique names
    assert len(names) == len(set(names)), f"duplicate gate names: {names}"
    # only valid statuses
    for g in gates:
        assert g.status in _STATUSES, f"invalid status for {g.name}: {g.status}"
    # every UNKNOWN gate is explainable (observation-driven / DB-derived)
    unknown = {g.name for g in gates if g.status == UNKNOWN}
    unexplained = unknown - _ALLOWED_UNKNOWN
    assert unexplained == set(), f"silently UNKNOWN gates: {unexplained}"
    # any UNKNOWN or FAIL => NOT-READY
    if any(g.status in {UNKNOWN, FAIL} for g in gates):
        assert launch_overall_ready(gates) is False


def test_launch_ready_is_reachable_with_all_pass():
    synthetic = [
        Check("gate_a", PASS, "ok"),
        Check("gate_b", PASS, "ok"),
        Check("gate_c", PASS, "ok"),
    ]
    assert overall_ready(synthetic) is True


# --- mainnet gate-code coverage ----------------------------------------------

def test_mainnet_gate_codes_well_formed():
    codes = []
    for entry in MAINNET_GATE_CODES:
        assert isinstance(entry, tuple) and len(entry) == 3
        code, ext, req = entry
        assert isinstance(code, str) and code != ""
        assert isinstance(ext, bool)
        assert isinstance(req, bool)
        codes.append(code)
    # codes are unique
    assert len(codes) == len(set(codes))
    # at least one blocked_required external gate exists
    assert any(ext and req for _, ext, req in MAINNET_GATE_CODES)


# --- external gate never satisfied without evidence --------------------------

def test_external_gate_not_satisfied_without_evidence():
    external_code = next(code for code, ext, _ in MAINNET_GATE_CODES if ext)
    report = aggregate_readiness(
        lifecycle_state="CONFIGURED",
        requested_environment="mainnet",
        satisfied_gates=frozenset({external_code}),
    )
    blocker = next(b for b in report.blockers if b.code == external_code)
    # Marked satisfied but no evidence_ref => must be BLOCKED, not SATISFIED.
    assert blocker.status is BlockerStatus.BLOCKED
    assert report.readiness_state is ReadinessState.BLOCKED


# --- attestation fail-closed --------------------------------------------------

def test_build_info_is_fail_closed_placeholder():
    build_info_path = (
        Path(__file__).resolve().parents[3] / "build_info.json"
    )
    data = json.loads(build_info_path.read_text(encoding="utf-8"))
    assert data["tree_sha256"] is None
    assert data["source_git_sha"] is None
    assert data["migration_head"] is None


# --- submission-disabled config invariant ------------------------------------

def _valid_production_settings(**overrides) -> Settings:
    base = dict(
        environment="production",
        lighter_environment="mainnet",
        mainnet_api_url="https://api.rh.lighter.xyz",
        mainnet_ws_url="wss://api.rh.lighter.xyz/stream",
        prod_privy_app_id="prod-privy-app-id",
        prod_privy_wallet_id="prod-wallet-id",
        prod_privy_wallet_address="0x1111111111111111111111111111111111111111",
        live_submission_enabled=False,
    )
    base.update(overrides)
    return Settings(**base)


def test_default_settings_submission_disabled():
    assert settings.live_submission_enabled is False


def _clear_confirm(monkeypatch) -> None:
    for key in list(__import__("os").environ):
        if "CONFIRM" in key.upper():
            monkeypatch.delenv(key, raising=False)


def test_validate_production_config_rejects_submission_enabled_without_arming(monkeypatch):
    # Enabling submission without the confirm phrase + resolved indices fails closed.
    _clear_confirm(monkeypatch)
    with pytest.raises(RuntimeError, match="PURP_LIVE_SUBMISSION_CONFIRM"):
        validate_production_config(
            _valid_production_settings(live_submission_enabled=True)
        )


def test_validate_production_config_accepts_submission_when_fully_armed(monkeypatch):
    # Submission enables ONLY with the exact confirm phrase AND resolved indices.
    _clear_confirm(monkeypatch)
    monkeypatch.setenv(
        "PURP_LIVE_SUBMISSION_CONFIRM", "ENABLE-REAL-MONEY-MAINNET-ORDERS"
    )
    validate_production_config(
        _valid_production_settings(
            live_submission_enabled=True,
            mainnet_account_index=0,
            mainnet_api_key_index=0,
        )
    )
