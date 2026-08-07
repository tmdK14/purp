"""Authoritative launch-readiness aggregate (Plan 7, Phase 4 — read-only).

One PASS / FAIL / UNKNOWN gate list composed from:

* the Phase 1 production checks (:func:`app.ops.production_readiness.build_production_checks`
  — environment, official endpoints, signer private-network + zero public
  domains/proxies, submission-disabled, build provenance, …);
* Phase 3 platform-risk / reconciliation / risk signals read across all agents
  (:mod:`app.ops.platform_risk`);
* additional operational gates (migration head, OpenAPI drift, audit logging,
  secret scan, dependency scan, eligibility/fee/notification readiness) supplied
  as read-only observations.

``UNKNOWN`` is NEVER silently upgraded to PASS: a missing observation stays
UNKNOWN, and the overall verdict is READY only when every gate PASSes. Nothing
here mutates state, signs, or submits. Reasons are sanitized (no tokens/keys).
"""
from __future__ import annotations

from typing import Optional

from app.ops.production_readiness import (
    FAIL,
    PASS,
    UNKNOWN,
    Check,
    build_production_checks,
    format_report,
    overall_ready,
    readiness_totals,
)

__all__ = [
    "build_launch_gates",
    "launch_totals",
    "launch_overall_ready",
    "format_launch_report",
    "blocking_gates",
    "unresolved_gates",
]

# Additional operator gates that are observation-driven; UNKNOWN unless observed.
_OBSERVED_GATES: tuple[tuple[str, str], ...] = (
    ("database_migration_head", "migration_head_matches"),
    ("openapi_drift", "openapi_current"),
    ("audit_logging", "audit_logging_enabled"),
    ("secret_scan", "secret_scan_clean"),
    ("dependency_security_scan", "dependency_scan_clean"),
    ("eligibility_compliance_readiness", "eligibility_ready"),
    ("fee_system_readiness", "fee_system_ready"),
    ("notification_readiness", "notification_ready"),
)


def _bool_gate(name: str, value, *, ok: str, bad: str) -> Check:
    if value is None:
        return Check(name, UNKNOWN, "no observation")
    return Check(name, PASS if value else FAIL, ok if value else bad)


def _platform_gates(session) -> list[Check]:
    from app.ops.platform_risk import build_platform_risk

    p = build_platform_risk(session)
    gates: list[Check] = [
        Check(
            "reconciliation_health",
            PASS if p.stale_reconciliations == 0 else FAIL,
            f"stale_reconciliations={p.stale_reconciliations}",
        ),
        Check(
            "unknown_order_count",
            PASS if p.unknown_orders == 0 else FAIL,
            f"unknown_orders={p.unknown_orders}",
        ),
        Check(
            "unreconciled_order_count",
            PASS if p.unreconciled_orders == 0 else FAIL,
            f"unreconciled_orders={p.unreconciled_orders}",
        ),
        Check(
            "worker_heartbeat",
            PASS if p.stale_workers == 0 else FAIL,
            f"stale_workers={p.stale_workers}",
        ),
        # Aggregate exposure has no approved production threshold in this phase.
        Check(
            "platform_exposure_threshold",
            UNKNOWN,
            "no approved production exposure threshold (UNCONFIGURED)",
        ),
        Check("active_agents", PASS, f"active={p.active_agents}"),
        Check("halted_agents", PASS, f"halted={p.halted_agents}"),
    ]
    return gates


def _risk_engine_gate() -> Check:
    try:
        from app.trading.risk.engine import evaluate_risk  # noqa: F401

        return Check("risk_engine_health", PASS, "risk engine importable and pure")
    except Exception:  # pragma: no cover - import failure would be a real defect
        return Check("risk_engine_health", FAIL, "risk engine import failed")


def build_launch_gates(
    settings,
    *,
    session=None,
    observations: Optional[dict] = None,
) -> list[Check]:
    """Compose the authoritative launch-gate list (read-only)."""
    obs = observations or {}
    checks: list[Check] = list(build_production_checks(settings, obs))
    checks.append(_risk_engine_gate())
    if session is not None:
        checks.extend(_platform_gates(session))
    else:
        checks.append(Check("platform_risk_aggregate", UNKNOWN, "no db session"))
    # Observation-driven operational gates (UNKNOWN unless supplied).
    for gate_name, obs_key in _OBSERVED_GATES:
        checks.append(
            _bool_gate(
                gate_name, obs.get(obs_key),
                ok=f"{obs_key}=true", bad=f"{obs_key}=false",
            )
        )
    # Submission-disabled invariant is already asserted by build_production_checks
    # (submission_disabled); keep it authoritative there.
    return checks


def launch_totals(checks: list[Check]) -> dict[str, int]:
    return readiness_totals(checks)


def launch_overall_ready(checks: list[Check]) -> bool:
    return overall_ready(checks)


def blocking_gates(checks: list[Check]) -> list[str]:
    return [c.name for c in checks if c.status == FAIL]


def unresolved_gates(checks: list[Check]) -> list[str]:
    return [c.name for c in checks if c.status == UNKNOWN]


def format_launch_report(checks: list[Check]) -> str:
    return format_report(checks)
