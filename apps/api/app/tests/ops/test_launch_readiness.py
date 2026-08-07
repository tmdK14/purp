"""Plan 7 Phase 4 — authoritative launch-readiness aggregate (read-only).

These exercise :mod:`app.ops.launch_readiness` as a pure mapping: gates are
well-formed, UNKNOWN is never silently upgraded to PASS, the overall verdict is
NOT-READY while any gate is UNKNOWN or FAIL, and platform gates appear only when
a DB session is supplied.
"""
from __future__ import annotations

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401  register tables
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.config import Settings
from app.ops.launch_readiness import (
    blocking_gates,
    build_launch_gates,
    launch_overall_ready,
    launch_totals,
    unresolved_gates,
)
from app.ops.production_readiness import (
    FAIL,
    PASS,
    UNKNOWN,
    Check,
    overall_ready,
)

_STATUSES = {PASS, FAIL, UNKNOWN}

# The observation-driven operator gates and the obs key that resolves each one.
_OBSERVED = {
    "database_migration_head": "migration_head_matches",
    "openapi_drift": "openapi_current",
    "audit_logging": "audit_logging_enabled",
    "secret_scan": "secret_scan_clean",
    "dependency_security_scan": "dependency_scan_clean",
    "eligibility_compliance_readiness": "eligibility_ready",
    "fee_system_readiness": "fee_system_ready",
    "notification_readiness": "notification_ready",
}


def _settings() -> Settings:
    return Settings(environment="development")


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _by_name(checks: list[Check]) -> dict[str, Check]:
    return {c.name: c for c in checks}


def test_gates_are_well_formed():
    checks = build_launch_gates(_settings(), observations={})
    assert checks, "expected a non-empty gate list"
    for c in checks:
        assert isinstance(c.name, str) and c.name
        assert c.status in _STATUSES
        assert isinstance(c.reason, str)
    # Names are unique enough to be addressable.
    names = [c.name for c in checks]
    assert len(names) == len(set(names))


def test_submission_disabled_gate_passes_on_default_settings():
    checks = _by_name(build_launch_gates(_settings(), observations={}))
    assert "submission_disabled" in checks
    assert checks["submission_disabled"].status == PASS


def test_observed_gates_unknown_until_observed():
    checks = _by_name(build_launch_gates(_settings(), observations={}))
    for gate in _OBSERVED:
        assert checks[gate].status == UNKNOWN


def test_observed_gate_true_passes_false_fails():
    for gate, key in _OBSERVED.items():
        passing = _by_name(build_launch_gates(_settings(), observations={key: True}))
        assert passing[gate].status == PASS
        failing = _by_name(build_launch_gates(_settings(), observations={key: False}))
        assert failing[gate].status == FAIL


def test_unknown_is_never_counted_as_pass():
    checks = build_launch_gates(_settings(), observations={})
    totals = launch_totals(checks)
    assert totals[PASS] + totals[FAIL] + totals[UNKNOWN] == len(checks)
    # Every gate the aggregate reports as UNKNOWN really is UNKNOWN.
    unresolved = set(unresolved_gates(checks))
    assert unresolved
    for c in checks:
        if c.name in unresolved:
            assert c.status == UNKNOWN
        # A PASS gate is never listed as unresolved.
        if c.status == PASS:
            assert c.name not in unresolved


def test_overall_not_ready_while_any_unknown_or_fail():
    checks = build_launch_gates(_settings(), observations={})
    totals = launch_totals(checks)
    assert totals[UNKNOWN] > 0  # default config leaves observation gates unknown
    assert launch_overall_ready(checks) is False
    # blocking = FAIL gates; unresolved = UNKNOWN gates; they never overlap.
    assert set(blocking_gates(checks)).isdisjoint(set(unresolved_gates(checks)))


def test_ready_reachable_on_synthetic_all_pass_check_list():
    all_pass = [Check(f"g{i}", PASS, "ok") for i in range(5)]
    assert overall_ready(all_pass) is True
    # A single UNKNOWN or FAIL flips the verdict.
    assert overall_ready(all_pass + [Check("u", UNKNOWN, "?")]) is False
    assert overall_ready(all_pass + [Check("f", FAIL, "x")]) is False


def test_platform_gates_appear_with_a_db_session():
    engine = _engine()
    with Session(engine) as session:
        checks = _by_name(build_launch_gates(_settings(), session=session, observations={}))
    for gate in (
        "reconciliation_health",
        "unknown_order_count",
        "unreconciled_order_count",
        "worker_heartbeat",
    ):
        assert gate in checks
        # Empty DB -> no stale/unknown/unreconciled signals -> PASS.
        assert checks[gate].status == PASS
    # Without a session, the platform view is a single UNKNOWN aggregate gate.
    no_session = _by_name(build_launch_gates(_settings(), observations={}))
    assert "reconciliation_health" not in no_session
    assert no_session["platform_risk_aggregate"].status == UNKNOWN
