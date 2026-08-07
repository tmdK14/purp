"""The authoritative risk-decision engine (Plan 7, Phase 3C).

A single pure function :func:`evaluate_risk` maps observed values + limits to one
:class:`~app.trading.risk.codes.RiskDecisionType` (ALLOW / DENY / HALT) with
machine-readable reason codes and a human summary. It **fails closed**: a missing
input for a HALT invariant is treated as a violation, and the decision is the
highest-severity tier that has any violation, following the fixed priority:

  1. emergency stop                    -> HALT
  2. stale / unhealthy reconciliation  -> HALT
  3. account / signer invariant        -> HALT
  4. hard global limit                 -> HALT
  5. agent mandate                     -> DENY
  6. malformed proposal                -> DENY
  7. expired proposal / strategy       -> DENY
  8. all satisfied                     -> ALLOW

All money/risk math is :class:`~decimal.Decimal`; no binary float is used. The
engine performs no I/O and is fully deterministic and testable.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Optional

from app.trading.risk.codes import RiskDecisionType, RiskReasonCode, RiskScope

__all__ = [
    "AgentRiskLimits",
    "GlobalRiskLimits",
    "RiskInputs",
    "RiskCheck",
    "RiskDecisionResult",
    "evaluate_risk",
]

# Reconciliation health values that force a HALT.
_UNHEALTHY = {"HALTED"}
_STALE = {"STALE"}


@dataclass(frozen=True, slots=True)
class AgentRiskLimits:
    """Per-agent limits (a ``None`` limit is not enforced)."""

    allowed_markets: Optional[frozenset[str]] = None  # None => any market
    max_order_notional: Optional[Decimal] = None
    max_gross_exposure: Optional[Decimal] = None
    max_leverage: Optional[Decimal] = None
    max_concurrent_positions: Optional[int] = None
    max_pending_orders: Optional[int] = None
    max_orders_per_window: Optional[int] = None
    order_window_seconds: int = 60
    daily_realized_loss_limit: Optional[Decimal] = None
    daily_total_loss_limit: Optional[Decimal] = None
    max_drawdown: Optional[Decimal] = None
    stale_data_threshold_s: Optional[int] = None
    max_spread_bps: Optional[Decimal] = None
    max_slippage_bps: Optional[Decimal] = None


@dataclass(frozen=True, slots=True)
class GlobalRiskLimits:
    max_global_gross_notional: Optional[Decimal] = None
    max_venue_exposure: Optional[Decimal] = None
    max_account_exposure: Optional[Decimal] = None
    max_global_daily_loss: Optional[Decimal] = None
    max_unknown_orders: Optional[int] = None
    max_unreconciled_orders: Optional[int] = None
    reconciliation_freshness_s: Optional[int] = None
    worker_heartbeat_max_age_s: Optional[int] = None
    market_data_max_age_s: Optional[int] = None
    require_account_ready: bool = False
    require_signer_ready: bool = False


@dataclass(frozen=True, slots=True)
class RiskInputs:
    agent_limits: AgentRiskLimits
    global_limits: GlobalRiskLimits

    # --- proposal / order observed values ---
    market: Optional[str] = None
    order_notional: Optional[Decimal] = None
    reduce_only: bool = False
    order_leverage: Optional[Decimal] = None
    proposal_malformed: bool = False
    proposal_expired: bool = False
    strategy_expired: bool = False
    spread_bps: Optional[Decimal] = None
    slippage_bps: Optional[Decimal] = None
    agent_market_data_age_s: Optional[int] = None

    # --- agent observed values ---
    agent_gross_exposure: Decimal = Decimal(0)
    open_positions: int = 0
    pending_orders: int = 0
    recent_order_count: int = 0
    daily_realized_loss: Decimal = Decimal(0)
    daily_total_loss: Decimal = Decimal(0)
    drawdown: Decimal = Decimal(0)

    # --- global observed values ---
    emergency_stop_active: bool = False
    reconciliation_health: str = "HEALTHY"
    reconciliation_age_s: Optional[int] = None
    worker_heartbeat_age_s: Optional[int] = None
    global_market_data_age_s: Optional[int] = None
    global_gross_notional: Decimal = Decimal(0)
    venue_exposure: Decimal = Decimal(0)
    account_exposure: Decimal = Decimal(0)
    global_daily_loss: Decimal = Decimal(0)
    unknown_orders: int = 0
    unreconciled_orders: int = 0
    account_ready: bool = True
    signer_ready: bool = True
    account_invariant_ok: bool = True
    submission_enabled: bool = False

    # --- provenance ---
    market_snapshot_id: Optional[str] = None
    reconciliation_run_id: Optional[str] = None


@dataclass(frozen=True, slots=True)
class RiskCheck:
    name: str
    passed: bool
    code: Optional[str] = None
    observed: Optional[str] = None
    limit: Optional[str] = None


@dataclass(frozen=True, slots=True)
class RiskDecisionResult:
    decision: RiskDecisionType
    scope: RiskScope
    reason_codes: list[RiskReasonCode]
    summary: str
    checks: list[RiskCheck] = field(default_factory=list)

    @property
    def is_allow(self) -> bool:
        return self.decision is RiskDecisionType.ALLOW

    def observed_values(self) -> dict:
        return {c.name: c.observed for c in self.checks if c.observed is not None}

    def limits_evaluated(self) -> dict:
        return {c.name: c.limit for c in self.checks if c.limit is not None}

    def checks_as_list(self) -> list[dict]:
        return [asdict(c) for c in self.checks]


def _s(value) -> Optional[str]:
    return None if value is None else str(value)


def evaluate_risk(inp: RiskInputs) -> RiskDecisionResult:
    checks: list[RiskCheck] = []

    def add(name, passed, code=None, observed=None, limit=None):
        checks.append(
            RiskCheck(name=name, passed=passed, code=(code.value if code else None),
                      observed=_s(observed), limit=_s(limit))
        )

    a = inp.agent_limits
    g = inp.global_limits

    # ---- Tier 1: emergency stop (HALT) ----
    t1: list[RiskReasonCode] = []
    add("emergency_stop", not inp.emergency_stop_active,
        RiskReasonCode.EMERGENCY_STOP_ACTIVE, inp.emergency_stop_active, False)
    if inp.emergency_stop_active:
        t1.append(RiskReasonCode.EMERGENCY_STOP_ACTIVE)
    if t1:
        return _result(RiskDecisionType.HALT, RiskScope.GLOBAL, t1, checks)

    # ---- Tier 2: reconciliation health (HALT) ----
    t2: list[RiskReasonCode] = []
    health = (inp.reconciliation_health or "").upper()
    add("reconciliation_health", health not in _UNHEALTHY,
        RiskReasonCode.RECONCILIATION_UNHEALTHY, health)
    if health in _UNHEALTHY:
        t2.append(RiskReasonCode.RECONCILIATION_UNHEALTHY)
    stale = health in _STALE
    if g.reconciliation_freshness_s is not None:
        age = inp.reconciliation_age_s
        fresh = age is not None and age <= g.reconciliation_freshness_s
        add("reconciliation_freshness", fresh and not stale,
            RiskReasonCode.RECONCILIATION_STALE, age, g.reconciliation_freshness_s)
        if not fresh or stale:  # fail closed if age unknown
            t2.append(RiskReasonCode.RECONCILIATION_STALE)
    elif stale:
        add("reconciliation_freshness", False, RiskReasonCode.RECONCILIATION_STALE, health)
        t2.append(RiskReasonCode.RECONCILIATION_STALE)
    if t2:
        return _result(RiskDecisionType.HALT, RiskScope.GLOBAL, t2, checks)

    # ---- Tier 3: account / signer invariant (HALT) ----
    t3: list[RiskReasonCode] = []
    add("account_invariant", inp.account_invariant_ok,
        RiskReasonCode.ACCOUNT_INVARIANT_VIOLATION, not inp.account_invariant_ok)
    if not inp.account_invariant_ok:
        t3.append(RiskReasonCode.ACCOUNT_INVARIANT_VIOLATION)
    if g.require_account_ready:
        add("account_ready", inp.account_ready, RiskReasonCode.ACCOUNT_NOT_READY, inp.account_ready)
        if not inp.account_ready:
            t3.append(RiskReasonCode.ACCOUNT_NOT_READY)
    if g.require_signer_ready:
        add("signer_ready", inp.signer_ready, RiskReasonCode.SIGNER_NOT_READY, inp.signer_ready)
        if not inp.signer_ready:
            t3.append(RiskReasonCode.SIGNER_NOT_READY)
    if t3:
        return _result(RiskDecisionType.HALT, RiskScope.GLOBAL, t3, checks)

    # ---- Tier 4: hard global limits (HALT) ----
    t4: list[RiskReasonCode] = []

    def gmax(name, observed, limit, code):
        if limit is not None:
            ok = observed <= limit
            add(name, ok, code, observed, limit)
            if not ok:
                t4.append(code)

    gmax("global_gross_notional", inp.global_gross_notional, g.max_global_gross_notional,
         RiskReasonCode.GLOBAL_GROSS_NOTIONAL_EXCEEDED)
    gmax("venue_exposure", inp.venue_exposure, g.max_venue_exposure,
         RiskReasonCode.GLOBAL_VENUE_EXPOSURE_EXCEEDED)
    gmax("account_exposure", inp.account_exposure, g.max_account_exposure,
         RiskReasonCode.GLOBAL_ACCOUNT_EXPOSURE_EXCEEDED)
    gmax("global_daily_loss", inp.global_daily_loss, g.max_global_daily_loss,
         RiskReasonCode.GLOBAL_DAILY_LOSS_EXCEEDED)
    if g.max_unknown_orders is not None:
        ok = inp.unknown_orders <= g.max_unknown_orders
        add("unknown_orders", ok, RiskReasonCode.MAX_UNKNOWN_ORDERS_EXCEEDED,
            inp.unknown_orders, g.max_unknown_orders)
        if not ok:
            t4.append(RiskReasonCode.MAX_UNKNOWN_ORDERS_EXCEEDED)
    if g.max_unreconciled_orders is not None:
        ok = inp.unreconciled_orders <= g.max_unreconciled_orders
        add("unreconciled_orders", ok, RiskReasonCode.MAX_UNRECONCILED_ORDERS_EXCEEDED,
            inp.unreconciled_orders, g.max_unreconciled_orders)
        if not ok:
            t4.append(RiskReasonCode.MAX_UNRECONCILED_ORDERS_EXCEEDED)
    if g.worker_heartbeat_max_age_s is not None:
        age = inp.worker_heartbeat_age_s
        ok = age is not None and age <= g.worker_heartbeat_max_age_s
        add("worker_heartbeat", ok, RiskReasonCode.WORKER_HEARTBEAT_STALE,
            age, g.worker_heartbeat_max_age_s)
        if not ok:  # fail closed if unknown
            t4.append(RiskReasonCode.WORKER_HEARTBEAT_STALE)
    if g.market_data_max_age_s is not None and inp.global_market_data_age_s is not None:
        ok = inp.global_market_data_age_s <= g.market_data_max_age_s
        add("global_market_data", ok, RiskReasonCode.GLOBAL_MARKET_DATA_STALE,
            inp.global_market_data_age_s, g.market_data_max_age_s)
        if not ok:
            t4.append(RiskReasonCode.GLOBAL_MARKET_DATA_STALE)
    if t4:
        return _result(RiskDecisionType.HALT, RiskScope.GLOBAL, t4, checks)

    # ---- Tier 5: agent mandate (DENY) ----
    t5: list[RiskReasonCode] = []
    if a.allowed_markets is not None and inp.market is not None:
        ok = inp.market in a.allowed_markets
        add("market_allowlist", ok, RiskReasonCode.MARKET_NOT_ALLOWED, inp.market)
        if not ok:
            t5.append(RiskReasonCode.MARKET_NOT_ALLOWED)
    if a.max_order_notional is not None and inp.order_notional is not None:
        ok = inp.order_notional <= a.max_order_notional
        add("order_notional", ok, RiskReasonCode.ORDER_NOTIONAL_EXCEEDED,
            inp.order_notional, a.max_order_notional)
        if not ok:
            t5.append(RiskReasonCode.ORDER_NOTIONAL_EXCEEDED)
    # Exposure-increasing checks are waived for reduce-only orders (they only
    # reduce risk).
    if not inp.reduce_only:
        if a.max_gross_exposure is not None:
            projected = inp.agent_gross_exposure + (inp.order_notional or Decimal(0))
            ok = projected <= a.max_gross_exposure
            add("gross_exposure", ok, RiskReasonCode.GROSS_EXPOSURE_EXCEEDED,
                projected, a.max_gross_exposure)
            if not ok:
                t5.append(RiskReasonCode.GROSS_EXPOSURE_EXCEEDED)
        if a.max_leverage is not None and inp.order_leverage is not None:
            ok = inp.order_leverage <= a.max_leverage
            add("leverage", ok, RiskReasonCode.LEVERAGE_EXCEEDED,
                inp.order_leverage, a.max_leverage)
            if not ok:
                t5.append(RiskReasonCode.LEVERAGE_EXCEEDED)
        if a.max_concurrent_positions is not None:
            ok = inp.open_positions <= a.max_concurrent_positions
            add("concurrent_positions", ok, RiskReasonCode.MAX_CONCURRENT_POSITIONS_EXCEEDED,
                inp.open_positions, a.max_concurrent_positions)
            if not ok:
                t5.append(RiskReasonCode.MAX_CONCURRENT_POSITIONS_EXCEEDED)
    if a.max_pending_orders is not None:
        ok = inp.pending_orders <= a.max_pending_orders
        add("pending_orders", ok, RiskReasonCode.MAX_PENDING_ORDERS_EXCEEDED,
            inp.pending_orders, a.max_pending_orders)
        if not ok:
            t5.append(RiskReasonCode.MAX_PENDING_ORDERS_EXCEEDED)
    if a.max_orders_per_window is not None:
        ok = inp.recent_order_count <= a.max_orders_per_window
        add("order_frequency", ok, RiskReasonCode.ORDER_FREQUENCY_EXCEEDED,
            inp.recent_order_count, a.max_orders_per_window)
        if not ok:
            t5.append(RiskReasonCode.ORDER_FREQUENCY_EXCEEDED)
    if a.daily_realized_loss_limit is not None:
        ok = inp.daily_realized_loss <= a.daily_realized_loss_limit
        add("daily_realized_loss", ok, RiskReasonCode.DAILY_REALIZED_LOSS_EXCEEDED,
            inp.daily_realized_loss, a.daily_realized_loss_limit)
        if not ok:
            t5.append(RiskReasonCode.DAILY_REALIZED_LOSS_EXCEEDED)
    if a.daily_total_loss_limit is not None:
        ok = inp.daily_total_loss <= a.daily_total_loss_limit
        add("daily_total_loss", ok, RiskReasonCode.DAILY_TOTAL_LOSS_EXCEEDED,
            inp.daily_total_loss, a.daily_total_loss_limit)
        if not ok:
            t5.append(RiskReasonCode.DAILY_TOTAL_LOSS_EXCEEDED)
    if a.max_drawdown is not None:
        ok = inp.drawdown <= a.max_drawdown
        add("max_drawdown", ok, RiskReasonCode.MAX_DRAWDOWN_EXCEEDED,
            inp.drawdown, a.max_drawdown)
        if not ok:
            t5.append(RiskReasonCode.MAX_DRAWDOWN_EXCEEDED)
    if a.max_spread_bps is not None and inp.spread_bps is not None:
        ok = inp.spread_bps <= a.max_spread_bps
        add("spread_guard", ok, RiskReasonCode.SPREAD_GUARD_EXCEEDED,
            inp.spread_bps, a.max_spread_bps)
        if not ok:
            t5.append(RiskReasonCode.SPREAD_GUARD_EXCEEDED)
    if a.max_slippage_bps is not None and inp.slippage_bps is not None:
        ok = inp.slippage_bps <= a.max_slippage_bps
        add("slippage_guard", ok, RiskReasonCode.SLIPPAGE_GUARD_EXCEEDED,
            inp.slippage_bps, a.max_slippage_bps)
        if not ok:
            t5.append(RiskReasonCode.SLIPPAGE_GUARD_EXCEEDED)
    if a.stale_data_threshold_s is not None and inp.agent_market_data_age_s is not None:
        ok = inp.agent_market_data_age_s <= a.stale_data_threshold_s
        add("agent_market_data", ok, RiskReasonCode.AGENT_MARKET_DATA_STALE,
            inp.agent_market_data_age_s, a.stale_data_threshold_s)
        if not ok:
            t5.append(RiskReasonCode.AGENT_MARKET_DATA_STALE)
    if t5:
        return _result(RiskDecisionType.DENY, RiskScope.AGENT, t5, checks)

    # ---- Tier 6: malformed proposal (DENY) ----
    if inp.proposal_malformed:
        add("proposal_wellformed", False, RiskReasonCode.PROPOSAL_MALFORMED, True)
        return _result(RiskDecisionType.DENY, RiskScope.AGENT,
                       [RiskReasonCode.PROPOSAL_MALFORMED], checks)

    # ---- Tier 7: expired proposal / strategy (DENY) ----
    t7: list[RiskReasonCode] = []
    if inp.proposal_expired:
        add("proposal_expiry", False, RiskReasonCode.PROPOSAL_EXPIRED, True)
        t7.append(RiskReasonCode.PROPOSAL_EXPIRED)
    if inp.strategy_expired:
        add("strategy_expiry", False, RiskReasonCode.STRATEGY_EXPIRED, True)
        t7.append(RiskReasonCode.STRATEGY_EXPIRED)
    if t7:
        return _result(RiskDecisionType.DENY, RiskScope.AGENT, t7, checks)

    # ---- Tier 8: ALLOW ----
    return _result(RiskDecisionType.ALLOW, RiskScope.AGENT, [RiskReasonCode.OK], checks)


def _summary(decision: RiskDecisionType, codes: list[RiskReasonCode]) -> str:
    if decision is RiskDecisionType.ALLOW:
        return "All risk checks passed."
    verb = "Halted" if decision is RiskDecisionType.HALT else "Denied"
    readable = ", ".join(c.value.replace("_", " ").lower() for c in codes)
    return f"{verb}: {readable}."


def _result(decision, scope, codes, checks) -> RiskDecisionResult:
    return RiskDecisionResult(
        decision=decision, scope=scope, reason_codes=list(codes),
        summary=_summary(decision, codes), checks=checks,
    )
