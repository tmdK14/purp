"""Plan 7 Phase 3C — the pure risk engine (:func:`evaluate_risk`).

Exercises every per-agent and global limit, exact-boundary behaviour, the
fail-closed priority ordering, the reduce-only waiver, missing-invariant
fail-closed handling, and that all money/risk math is Decimal (never float).
No I/O or database is used — the engine is pure.
"""
from __future__ import annotations

import dataclasses
from decimal import Decimal

import pytest

from app.trading.risk.codes import (
    DENY_CODES,
    HALT_CODES,
    RiskDecisionType,
    RiskReasonCode,
    RiskScope,
)
from app.trading.risk.engine import (
    AgentRiskLimits,
    GlobalRiskLimits,
    RiskCheck,
    RiskDecisionResult,
    RiskInputs,
    evaluate_risk,
)

D = Decimal


def make_inputs(agent=None, glob=None, **kw) -> RiskInputs:
    return RiskInputs(
        agent_limits=agent or AgentRiskLimits(),
        global_limits=glob or GlobalRiskLimits(),
        **kw,
    )


# --------------------------------------------------------------------------- #
# ALLOW / DENY / HALT happy paths + summary/reason_codes
# --------------------------------------------------------------------------- #
def test_allow_happy_path_bare_inputs():
    result = evaluate_risk(make_inputs())
    assert result.decision is RiskDecisionType.ALLOW
    assert result.scope is RiskScope.AGENT
    assert result.reason_codes == [RiskReasonCode.OK]
    assert result.summary == "All risk checks passed."
    assert result.is_allow is True


def test_deny_path_populates_codes_and_summary():
    result = evaluate_risk(
        make_inputs(
            agent=AgentRiskLimits(max_order_notional=D("100")),
            order_notional=D("101"),
        )
    )
    assert result.decision is RiskDecisionType.DENY
    assert result.scope is RiskScope.AGENT
    assert RiskReasonCode.ORDER_NOTIONAL_EXCEEDED in result.reason_codes
    assert result.summary.startswith("Denied:")
    assert result.is_allow is False


def test_halt_path_populates_codes_and_summary():
    result = evaluate_risk(make_inputs(emergency_stop_active=True))
    assert result.decision is RiskDecisionType.HALT
    assert result.scope is RiskScope.GLOBAL
    assert result.reason_codes == [RiskReasonCode.EMERGENCY_STOP_ACTIVE]
    assert result.summary.startswith("Halted:")


# --------------------------------------------------------------------------- #
# Per-agent mandate limits (DENY)
# --------------------------------------------------------------------------- #
def test_market_allowlist_denies_unlisted_market():
    a = AgentRiskLimits(allowed_markets=frozenset({"ETH"}))
    assert evaluate_risk(make_inputs(agent=a, market="BTC")).reason_codes == [
        RiskReasonCode.MARKET_NOT_ALLOWED
    ]
    # A listed market passes.
    assert evaluate_risk(make_inputs(agent=a, market="ETH")).decision is RiskDecisionType.ALLOW


def test_order_notional_limit():
    a = AgentRiskLimits(max_order_notional=D("100"))
    assert evaluate_risk(make_inputs(agent=a, order_notional=D("101"))).reason_codes == [
        RiskReasonCode.ORDER_NOTIONAL_EXCEEDED
    ]


def test_gross_exposure_limit_uses_projected_notional():
    a = AgentRiskLimits(max_gross_exposure=D("100"))
    r = evaluate_risk(
        make_inputs(agent=a, agent_gross_exposure=D("50"), order_notional=D("60"))
    )
    assert r.reason_codes == [RiskReasonCode.GROSS_EXPOSURE_EXCEEDED]


def test_leverage_limit():
    a = AgentRiskLimits(max_leverage=D("5"))
    assert evaluate_risk(make_inputs(agent=a, order_leverage=D("6"))).reason_codes == [
        RiskReasonCode.LEVERAGE_EXCEEDED
    ]


def test_concurrent_positions_limit():
    a = AgentRiskLimits(max_concurrent_positions=2)
    assert evaluate_risk(make_inputs(agent=a, open_positions=3)).reason_codes == [
        RiskReasonCode.MAX_CONCURRENT_POSITIONS_EXCEEDED
    ]


def test_pending_orders_limit():
    a = AgentRiskLimits(max_pending_orders=2)
    assert evaluate_risk(make_inputs(agent=a, pending_orders=3)).reason_codes == [
        RiskReasonCode.MAX_PENDING_ORDERS_EXCEEDED
    ]


def test_order_frequency_limit():
    a = AgentRiskLimits(max_orders_per_window=5)
    assert evaluate_risk(make_inputs(agent=a, recent_order_count=6)).reason_codes == [
        RiskReasonCode.ORDER_FREQUENCY_EXCEEDED
    ]


def test_daily_realized_loss_limit():
    a = AgentRiskLimits(daily_realized_loss_limit=D("100"))
    assert evaluate_risk(make_inputs(agent=a, daily_realized_loss=D("101"))).reason_codes == [
        RiskReasonCode.DAILY_REALIZED_LOSS_EXCEEDED
    ]


def test_daily_total_loss_limit():
    a = AgentRiskLimits(daily_total_loss_limit=D("100"))
    assert evaluate_risk(make_inputs(agent=a, daily_total_loss=D("101"))).reason_codes == [
        RiskReasonCode.DAILY_TOTAL_LOSS_EXCEEDED
    ]


def test_drawdown_limit():
    a = AgentRiskLimits(max_drawdown=D("100"))
    assert evaluate_risk(make_inputs(agent=a, drawdown=D("101"))).reason_codes == [
        RiskReasonCode.MAX_DRAWDOWN_EXCEEDED
    ]


def test_spread_guard_limit():
    a = AgentRiskLimits(max_spread_bps=D("10"))
    assert evaluate_risk(make_inputs(agent=a, spread_bps=D("11"))).reason_codes == [
        RiskReasonCode.SPREAD_GUARD_EXCEEDED
    ]


def test_slippage_guard_limit():
    a = AgentRiskLimits(max_slippage_bps=D("10"))
    assert evaluate_risk(make_inputs(agent=a, slippage_bps=D("11"))).reason_codes == [
        RiskReasonCode.SLIPPAGE_GUARD_EXCEEDED
    ]


def test_agent_stale_data_limit():
    a = AgentRiskLimits(stale_data_threshold_s=30)
    assert evaluate_risk(make_inputs(agent=a, agent_market_data_age_s=31)).reason_codes == [
        RiskReasonCode.AGENT_MARKET_DATA_STALE
    ]


# --------------------------------------------------------------------------- #
# Global hard limits (HALT)
# --------------------------------------------------------------------------- #
def test_global_gross_notional_limit():
    g = GlobalRiskLimits(max_global_gross_notional=D("1000"))
    r = evaluate_risk(make_inputs(glob=g, global_gross_notional=D("1001")))
    assert r.decision is RiskDecisionType.HALT
    assert r.reason_codes == [RiskReasonCode.GLOBAL_GROSS_NOTIONAL_EXCEEDED]


def test_global_venue_exposure_limit():
    g = GlobalRiskLimits(max_venue_exposure=D("1000"))
    assert evaluate_risk(make_inputs(glob=g, venue_exposure=D("1001"))).reason_codes == [
        RiskReasonCode.GLOBAL_VENUE_EXPOSURE_EXCEEDED
    ]


def test_global_account_exposure_limit():
    g = GlobalRiskLimits(max_account_exposure=D("1000"))
    assert evaluate_risk(make_inputs(glob=g, account_exposure=D("1001"))).reason_codes == [
        RiskReasonCode.GLOBAL_ACCOUNT_EXPOSURE_EXCEEDED
    ]


def test_global_daily_loss_limit():
    g = GlobalRiskLimits(max_global_daily_loss=D("1000"))
    assert evaluate_risk(make_inputs(glob=g, global_daily_loss=D("1001"))).reason_codes == [
        RiskReasonCode.GLOBAL_DAILY_LOSS_EXCEEDED
    ]


def test_max_unknown_orders_limit():
    g = GlobalRiskLimits(max_unknown_orders=0)
    assert evaluate_risk(make_inputs(glob=g, unknown_orders=1)).reason_codes == [
        RiskReasonCode.MAX_UNKNOWN_ORDERS_EXCEEDED
    ]


def test_max_unreconciled_orders_limit():
    g = GlobalRiskLimits(max_unreconciled_orders=0)
    assert evaluate_risk(make_inputs(glob=g, unreconciled_orders=1)).reason_codes == [
        RiskReasonCode.MAX_UNRECONCILED_ORDERS_EXCEEDED
    ]


def test_reconciliation_freshness_limit():
    g = GlobalRiskLimits(reconciliation_freshness_s=300)
    r = evaluate_risk(make_inputs(glob=g, reconciliation_age_s=301))
    assert r.decision is RiskDecisionType.HALT
    assert RiskReasonCode.RECONCILIATION_STALE in r.reason_codes


def test_worker_heartbeat_age_limit():
    g = GlobalRiskLimits(worker_heartbeat_max_age_s=60)
    r = evaluate_risk(make_inputs(glob=g, worker_heartbeat_age_s=61))
    assert r.reason_codes == [RiskReasonCode.WORKER_HEARTBEAT_STALE]


def test_market_data_age_limit():
    g = GlobalRiskLimits(market_data_max_age_s=60)
    r = evaluate_risk(make_inputs(glob=g, global_market_data_age_s=61))
    assert r.reason_codes == [RiskReasonCode.GLOBAL_MARKET_DATA_STALE]


def test_require_account_ready_invariant():
    g = GlobalRiskLimits(require_account_ready=True)
    r = evaluate_risk(make_inputs(glob=g, account_ready=False))
    assert r.reason_codes == [RiskReasonCode.ACCOUNT_NOT_READY]


def test_require_signer_ready_invariant():
    g = GlobalRiskLimits(require_signer_ready=True)
    r = evaluate_risk(make_inputs(glob=g, signer_ready=False))
    assert r.reason_codes == [RiskReasonCode.SIGNER_NOT_READY]


def test_account_invariant_violation():
    r = evaluate_risk(make_inputs(account_invariant_ok=False))
    assert r.reason_codes == [RiskReasonCode.ACCOUNT_INVARIANT_VIOLATION]


def test_reconciliation_unhealthy_halts():
    r = evaluate_risk(make_inputs(reconciliation_health="HALTED"))
    assert r.decision is RiskDecisionType.HALT
    assert RiskReasonCode.RECONCILIATION_UNHEALTHY in r.reason_codes


def test_reconciliation_stale_health_without_freshness_limit():
    # No numeric freshness limit configured, but health is STALE -> HALT.
    r = evaluate_risk(make_inputs(reconciliation_health="STALE"))
    assert RiskReasonCode.RECONCILIATION_STALE in r.reason_codes


# --------------------------------------------------------------------------- #
# Exact-boundary behaviour: observed == limit ALLOWs; +epsilon blocks.
# --------------------------------------------------------------------------- #
def test_order_notional_boundary_equal_allows():
    a = AgentRiskLimits(max_order_notional=D("100"))
    assert evaluate_risk(make_inputs(agent=a, order_notional=D("100"))).decision is RiskDecisionType.ALLOW
    assert evaluate_risk(
        make_inputs(agent=a, order_notional=D("100.00000000000001"))
    ).decision is RiskDecisionType.DENY


def test_concurrent_positions_boundary_equal_allows():
    a = AgentRiskLimits(max_concurrent_positions=2)
    assert evaluate_risk(make_inputs(agent=a, open_positions=2)).decision is RiskDecisionType.ALLOW
    assert evaluate_risk(make_inputs(agent=a, open_positions=3)).decision is RiskDecisionType.DENY


def test_global_gross_boundary_equal_allows():
    g = GlobalRiskLimits(max_global_gross_notional=D("1000"))
    assert evaluate_risk(make_inputs(glob=g, global_gross_notional=D("1000"))).decision is RiskDecisionType.ALLOW
    assert evaluate_risk(make_inputs(glob=g, global_gross_notional=D("1000.0000000001"))).decision is RiskDecisionType.HALT


def test_reconciliation_freshness_boundary_equal_allows():
    g = GlobalRiskLimits(reconciliation_freshness_s=300)
    assert evaluate_risk(make_inputs(glob=g, reconciliation_age_s=300)).decision is RiskDecisionType.ALLOW
    assert evaluate_risk(make_inputs(glob=g, reconciliation_age_s=301)).decision is RiskDecisionType.HALT


def test_worker_heartbeat_boundary_equal_allows():
    g = GlobalRiskLimits(worker_heartbeat_max_age_s=60)
    assert evaluate_risk(make_inputs(glob=g, worker_heartbeat_age_s=60)).decision is RiskDecisionType.ALLOW
    assert evaluate_risk(make_inputs(glob=g, worker_heartbeat_age_s=61)).decision is RiskDecisionType.HALT


# --------------------------------------------------------------------------- #
# Fail-closed: missing HALT-invariant inputs are treated as violations.
# --------------------------------------------------------------------------- #
def test_missing_heartbeat_age_fails_closed():
    g = GlobalRiskLimits(worker_heartbeat_max_age_s=60)
    r = evaluate_risk(make_inputs(glob=g, worker_heartbeat_age_s=None))
    assert r.decision is RiskDecisionType.HALT
    assert r.reason_codes == [RiskReasonCode.WORKER_HEARTBEAT_STALE]


def test_missing_reconciliation_age_fails_closed():
    g = GlobalRiskLimits(reconciliation_freshness_s=300)
    r = evaluate_risk(make_inputs(glob=g, reconciliation_age_s=None))
    assert r.decision is RiskDecisionType.HALT
    assert RiskReasonCode.RECONCILIATION_STALE in r.reason_codes


# --------------------------------------------------------------------------- #
# Reduce-only waiver.
# --------------------------------------------------------------------------- #
def test_reduce_only_waives_exposure_leverage_and_positions():
    a = AgentRiskLimits(
        max_gross_exposure=D("100"),
        max_leverage=D("1"),
        max_concurrent_positions=0,
    )
    r = evaluate_risk(
        make_inputs(
            agent=a,
            reduce_only=True,
            agent_gross_exposure=D("500"),
            order_notional=D("500"),
            order_leverage=D("50"),
            open_positions=99,
        )
    )
    assert r.decision is RiskDecisionType.ALLOW


def test_reduce_only_does_not_waive_order_notional():
    a = AgentRiskLimits(max_order_notional=D("100"))
    r = evaluate_risk(make_inputs(agent=a, reduce_only=True, order_notional=D("101")))
    assert r.decision is RiskDecisionType.DENY
    assert r.reason_codes == [RiskReasonCode.ORDER_NOTIONAL_EXCEEDED]


# --------------------------------------------------------------------------- #
# Malformed / expired proposal (DENY, lowest severity).
# --------------------------------------------------------------------------- #
def test_malformed_proposal_denies():
    r = evaluate_risk(make_inputs(proposal_malformed=True))
    assert r.reason_codes == [RiskReasonCode.PROPOSAL_MALFORMED]


def test_expired_proposal_denies():
    r = evaluate_risk(make_inputs(proposal_expired=True))
    assert r.reason_codes == [RiskReasonCode.PROPOSAL_EXPIRED]


def test_strategy_expired_denies():
    r = evaluate_risk(make_inputs(strategy_expired=True))
    assert r.reason_codes == [RiskReasonCode.STRATEGY_EXPIRED]


# --------------------------------------------------------------------------- #
# Fail-closed PRIORITY ordering (highest-severity tier wins).
# --------------------------------------------------------------------------- #
def _all_violations() -> RiskInputs:
    return make_inputs(
        agent=AgentRiskLimits(max_order_notional=D("10")),
        glob=GlobalRiskLimits(max_global_gross_notional=D("10")),
        emergency_stop_active=True,
        reconciliation_health="HALTED",
        account_invariant_ok=False,
        global_gross_notional=D("100"),
        order_notional=D("100"),
        proposal_malformed=True,
        proposal_expired=True,
    )


def test_priority_emergency_beats_everything():
    r = evaluate_risk(_all_violations())
    assert r.decision is RiskDecisionType.HALT
    assert r.reason_codes == [RiskReasonCode.EMERGENCY_STOP_ACTIVE]


def test_priority_reconciliation_beats_account_and_below():
    inp = dataclasses.replace(_all_violations(), emergency_stop_active=False)
    r = evaluate_risk(inp)
    assert r.decision is RiskDecisionType.HALT
    assert RiskReasonCode.RECONCILIATION_UNHEALTHY in r.reason_codes


def test_priority_account_beats_global_and_below():
    inp = dataclasses.replace(
        _all_violations(), emergency_stop_active=False, reconciliation_health="HEALTHY"
    )
    r = evaluate_risk(inp)
    assert r.decision is RiskDecisionType.HALT
    assert r.reason_codes == [RiskReasonCode.ACCOUNT_INVARIANT_VIOLATION]


def test_priority_global_beats_agent_and_below():
    inp = dataclasses.replace(
        _all_violations(),
        emergency_stop_active=False,
        reconciliation_health="HEALTHY",
        account_invariant_ok=True,
    )
    r = evaluate_risk(inp)
    assert r.decision is RiskDecisionType.HALT
    assert r.reason_codes == [RiskReasonCode.GLOBAL_GROSS_NOTIONAL_EXCEEDED]


def test_priority_agent_deny_beats_malformed_and_expired():
    inp = dataclasses.replace(
        _all_violations(),
        emergency_stop_active=False,
        reconciliation_health="HEALTHY",
        account_invariant_ok=True,
        global_gross_notional=D("0"),
    )
    r = evaluate_risk(inp)
    assert r.decision is RiskDecisionType.DENY
    assert r.reason_codes == [RiskReasonCode.ORDER_NOTIONAL_EXCEEDED]


def test_priority_malformed_beats_expired():
    inp = dataclasses.replace(
        _all_violations(),
        emergency_stop_active=False,
        reconciliation_health="HEALTHY",
        account_invariant_ok=True,
        global_gross_notional=D("0"),
        order_notional=D("0"),
    )
    r = evaluate_risk(inp)
    assert r.decision is RiskDecisionType.DENY
    assert r.reason_codes == [RiskReasonCode.PROPOSAL_MALFORMED]


def test_priority_expired_is_lowest():
    inp = dataclasses.replace(
        _all_violations(),
        emergency_stop_active=False,
        reconciliation_health="HEALTHY",
        account_invariant_ok=True,
        global_gross_notional=D("0"),
        order_notional=D("0"),
        proposal_malformed=False,
    )
    r = evaluate_risk(inp)
    assert r.decision is RiskDecisionType.DENY
    assert r.reason_codes == [RiskReasonCode.PROPOSAL_EXPIRED]


# --------------------------------------------------------------------------- #
# Decimal-only math (no binary float error).
# --------------------------------------------------------------------------- #
def test_gross_exposure_uses_exact_decimal_math():
    # 0.1 + 0.2 == 0.3 exactly under Decimal; a float would overshoot 0.3.
    a = AgentRiskLimits(max_gross_exposure=D("0.3"))
    r = evaluate_risk(
        make_inputs(agent=a, agent_gross_exposure=D("0.1"), order_notional=D("0.2"))
    )
    assert r.decision is RiskDecisionType.ALLOW


def test_checks_store_stringified_decimals_not_floats():
    a = AgentRiskLimits(max_order_notional=D("100"))
    r = evaluate_risk(make_inputs(agent=a, order_notional=D("101")))
    check = next(c for c in r.checks if c.name == "order_notional")
    assert check.observed == "101"
    assert check.limit == "100"
    # Round-trips as an exact Decimal (never a lossy float repr).
    assert D(check.observed) == D("101")


# --------------------------------------------------------------------------- #
# RiskDecisionResult accessors.
# --------------------------------------------------------------------------- #
def test_result_accessors_expose_checks():
    a = AgentRiskLimits(max_order_notional=D("100"))
    r = evaluate_risk(make_inputs(agent=a, order_notional=D("101")))
    observed = r.observed_values()
    limits = r.limits_evaluated()
    assert observed["order_notional"] == "101"
    assert limits["order_notional"] == "100"
    as_list = r.checks_as_list()
    assert isinstance(as_list, list) and all(isinstance(c, dict) for c in as_list)
    assert any(c["name"] == "order_notional" for c in as_list)


def test_code_partitioning_matches_engine_tiers():
    # Sanity: every HALT reason the engine can emit is in HALT_CODES; likewise DENY.
    assert RiskReasonCode.EMERGENCY_STOP_ACTIVE in HALT_CODES
    assert RiskReasonCode.ORDER_NOTIONAL_EXCEEDED in DENY_CODES
    assert HALT_CODES.isdisjoint(DENY_CODES)
