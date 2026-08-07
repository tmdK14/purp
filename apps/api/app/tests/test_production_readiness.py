"""Plan 7 — production-readiness evaluation (UNKNOWN never becomes PASS)."""
from __future__ import annotations

from app.config import Settings
from app.ops.production_readiness import (
    PASS,
    UNKNOWN,
    build_production_checks,
    overall_ready,
    readiness_totals,
)
from app.venues.lighter import mainnet_facts as facts


def _prod_settings(**over) -> Settings:
    base = dict(
        environment="production",
        lighter_environment="mainnet",
        mainnet_api_url=facts.MAINNET_API_URL,
        mainnet_ws_url=facts.MAINNET_WS_URL,
        live_submission_enabled=False,
        mainnet_account_index=-1,
        mainnet_api_key_index=-1,
    )
    base.update(over)
    return Settings(**base)


def _by_name(checks):
    return {c.name: c for c in checks}


def test_phase1_production_is_not_ready_but_core_passes():
    checks = build_production_checks(_prod_settings(), observations=None)
    by = _by_name(checks)
    assert by["deployment_environment_production"].status == PASS
    assert by["venue_environment_mainnet"].status == PASS
    assert by["official_api_url_matches"].status == PASS
    assert by["official_ws_url_matches"].status == PASS
    assert by["signing_domain_is_466324"].status == PASS
    assert by["no_testnet_endpoint_configured"].status == PASS
    assert by["submission_disabled"].status == PASS
    assert by["emergency_stop_available"].status == PASS
    # unresolved indices -> UNKNOWN (never PASS)
    assert by["account_index"].status == UNKNOWN
    assert by["api_key_index"].status == UNKNOWN
    # no observations -> network/health checks UNKNOWN, not PASS
    assert by["api_reachable"].status == UNKNOWN
    assert by["worker_healthy"].status == UNKNOWN
    assert by["signer_public_domains_zero"].status == UNKNOWN
    # overall NOT-READY
    assert overall_ready(checks) is False


def test_unknown_never_silently_passes():
    checks = build_production_checks(_prod_settings(), observations={})
    for c in checks:
        if c.status == UNKNOWN:
            assert "no observation" in c.reason or c.reason in {"unresolved", "unknown"}


def test_testnet_signer_url_fails():
    checks = build_production_checks(
        _prod_settings(signer_base_url="http://signer.testnet.internal")
    )
    assert _by_name(checks)["no_testnet_endpoint_configured"].status == "FAIL"


def test_submission_enabled_fails():
    checks = build_production_checks(_prod_settings(live_submission_enabled=True))
    assert _by_name(checks)["submission_disabled"].status == "FAIL"


def test_fully_resolved_scenario_is_ready():
    checks = build_production_checks(
        _prod_settings(mainnet_account_index=551, mainnet_api_key_index=2),
        observations={
            "api_reachable": True, "market_fresh": True, "worker_healthy": True,
            "signer_private": True, "signer_public_domains": 0, "signer_tcp_proxies": 0,
            "signer_durable_custody": True, "signer_prod_key_present": True,
            "registration_status": "REGISTERED", "collateral_balance": "1000",
            "unknown_commands": 0, "unreconciled_orders": 0,
            "build_provenance": "sha abc verified across api/worker/signer",
        },
    )
    totals = readiness_totals(checks)
    assert totals[UNKNOWN] == 0
    assert overall_ready(checks) is True
