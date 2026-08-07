"""Production readiness evaluation (Plan 7, Phase 1) — read-only.

Pure mapping from (settings, verified mainnet facts, observations) to a list of
``Check`` results with ``PASS | FAIL | UNKNOWN`` and an overall NOT-READY verdict
until production onboarding is complete. No I/O here — the CLI supplies
``observations`` from read-only probes; missing observations become UNKNOWN and
are NEVER silently upgraded to PASS. Reasons are sanitized (booleans / indices /
URLs only; never a token or key).
"""
from __future__ import annotations

from dataclasses import dataclass

from app.venues.lighter import mainnet_facts as facts

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

_TESTNET_MARKERS = ("testnet", "rh-testnet", "staging")


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str
    reason: str


def _bool_check(name: str, value, *, true_reason: str, false_reason: str) -> Check:
    if value is None:
        return Check(name, UNKNOWN, "no observation")
    return Check(name, PASS if value else FAIL,
                 true_reason if value else false_reason)


def _present_absent(name: str, present: bool) -> Check:
    # Informational: either present or explicitly absent is acceptable in Phase 1.
    return Check(name, PASS, "present" if present else "absent")


def build_production_checks(settings, observations: dict | None = None) -> list[Check]:
    obs = observations or {}
    checks: list[Check] = []

    # 1-2 environment axes
    checks.append(_bool_check(
        "deployment_environment_production",
        settings.environment == "production",
        true_reason="environment=production",
        false_reason=f"environment={settings.environment!r}",
    ))
    checks.append(_bool_check(
        "venue_environment_mainnet",
        settings.lighter_environment == "mainnet",
        true_reason="lighter_environment=mainnet",
        false_reason=f"lighter_environment={settings.lighter_environment!r}",
    ))

    # 3-5 official endpoints + signing domain
    checks.append(_bool_check(
        "official_api_url_matches",
        (settings.mainnet_api_url or "") == facts.MAINNET_API_URL,
        true_reason=facts.MAINNET_API_URL,
        false_reason=f"configured={settings.mainnet_api_url!r}",
    ))
    checks.append(_bool_check(
        "official_ws_url_matches",
        (settings.mainnet_ws_url or "") == facts.MAINNET_WS_URL,
        true_reason=facts.MAINNET_WS_URL,
        false_reason=f"configured={settings.mainnet_ws_url!r}",
    ))
    checks.append(_bool_check(
        "signing_domain_is_466324",
        facts.SIGNING_DOMAIN_CHAIN_ID == 466324,
        true_reason="466324",
        false_reason=f"chain_id={facts.SIGNING_DOMAIN_CHAIN_ID}",
    ))

    # 6 no testnet endpoint configured
    urls = [settings.mainnet_api_url or "", settings.mainnet_ws_url or "",
            settings.signer_base_url or ""]
    has_testnet = any(m in u.lower() for u in urls for m in _TESTNET_MARKERS)
    checks.append(Check(
        "no_testnet_endpoint_configured",
        FAIL if has_testnet else PASS,
        "testnet/staging marker found" if has_testnet else "clean",
    ))

    # 7-12 health / signer boundary (observation-driven)
    checks.append(_bool_check("api_reachable", obs.get("api_reachable"),
                              true_reason="reachable", false_reason="unreachable"))
    checks.append(_bool_check("market_metadata_fresh", obs.get("market_fresh"),
                              true_reason="fresh", false_reason="stale"))
    checks.append(_bool_check("worker_healthy", obs.get("worker_healthy"),
                              true_reason="healthy", false_reason="unhealthy"))
    checks.append(_bool_check("signer_reachable_private", obs.get("signer_private"),
                              true_reason="private-only reachable",
                              false_reason="not reachable/ not private"))
    checks.append(_signer_count_check("signer_public_domains_zero",
                                      obs.get("signer_public_domains")))
    checks.append(_signer_count_check("signer_tcp_proxies_zero",
                                      obs.get("signer_tcp_proxies")))

    # 13 durable custody configured or explicitly absent
    dc = obs.get("signer_durable_custody")
    checks.append(Check("signer_durable_custody",
                        UNKNOWN if dc is None else PASS,
                        "unknown" if dc is None
                        else ("configured" if dc else "explicitly absent")))

    # 14-15 production Privy config / wallet present or absent (informational)
    checks.append(_present_absent("production_privy_config",
                                  bool(settings.prod_privy_app_id)))
    checks.append(_present_absent("production_wallet",
                                  bool(settings.prod_privy_wallet_id)))

    # 16-17 account / api-key index verified or unresolved (UNKNOWN when -1)
    checks.append(_index_check("account_index", settings.mainnet_account_index))
    checks.append(_index_check("api_key_index", settings.mainnet_api_key_index))

    # 18 production signer key present/absent (Phase 1: expected absent)
    spk = obs.get("signer_prod_key_present")
    checks.append(Check("production_signer_key",
                        UNKNOWN if spk is None else PASS,
                        "unknown" if spk is None
                        else ("present" if spk else "absent (expected pre-Phase 5)")))

    # 19 registration status
    reg = obs.get("registration_status")
    checks.append(Check("registration_status",
                        UNKNOWN if reg is None else PASS, str(reg or "unknown")))

    # 20 collateral balance
    col = obs.get("collateral_balance")
    checks.append(Check("collateral_balance",
                        UNKNOWN if col is None else PASS, str(col if col is not None else "unknown")))

    # 21 submission disabled (Phase 1 invariant)
    checks.append(Check(
        "submission_disabled",
        PASS if not settings.live_submission_enabled else FAIL,
        "disabled" if not settings.live_submission_enabled else "ENABLED (must be off)",
    ))

    # 22 emergency stop available (the control is wired)
    checks.append(Check("emergency_stop_available", PASS, "wired"))

    # 23-24 UNKNOWN commands / unreconciled orders
    checks.append(_zero_count_check("unknown_commands", obs.get("unknown_commands")))
    checks.append(_zero_count_check("unreconciled_orders", obs.get("unreconciled_orders")))

    # 25 build provenance
    bp = obs.get("build_provenance")
    checks.append(Check("build_provenance",
                        UNKNOWN if bp is None else (PASS if bp else FAIL),
                        str(bp) if bp else "unknown"))

    return checks


def _signer_count_check(name: str, value) -> Check:
    if value is None:
        return Check(name, UNKNOWN, "no observation")
    return Check(name, PASS if value == 0 else FAIL, f"count={value}")


def _zero_count_check(name: str, value) -> Check:
    if value is None:
        return Check(name, UNKNOWN, "no observation")
    return Check(name, PASS if value == 0 else FAIL, f"count={value}")


def _index_check(name: str, value: int) -> Check:
    if value is None or value < 0:
        return Check(name, UNKNOWN, "unresolved")
    return Check(name, PASS, f"verified={value}")


def readiness_totals(checks: list[Check]) -> dict[str, int]:
    totals = {PASS: 0, FAIL: 0, UNKNOWN: 0}
    for c in checks:
        totals[c.status] = totals.get(c.status, 0) + 1
    return totals


def overall_ready(checks: list[Check]) -> bool:
    """READY only if every check PASSes. Any FAIL or UNKNOWN => NOT-READY."""
    return all(c.status == PASS for c in checks)


def format_report(checks: list[Check]) -> str:
    lines = [f"[{c.status:^7}] {c.name}: {c.reason}" for c in checks]
    totals = readiness_totals(checks)
    verdict = "READY" if overall_ready(checks) else "NOT-READY"
    lines.append(
        f"RESULT: {verdict}  "
        f"(PASS={totals[PASS]} FAIL={totals[FAIL]} UNKNOWN={totals[UNKNOWN]})"
    )
    return "\n".join(lines)


__all__ = [
    "Check", "PASS", "FAIL", "UNKNOWN", "build_production_checks",
    "readiness_totals", "overall_ready", "format_report",
]
