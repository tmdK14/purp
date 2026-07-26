"""The 25 deterministic risk rules.

Each rule is a **pure function of ``(RiskContext, IntentPlan)``**: it reads no
session, takes no clock reading of its own (only ``context.now`` / ``plan.now``),
performs no I/O, and mutates neither argument. Given identical inputs a rule
returns an identical :class:`RuleResult` regardless of the ambient ``decimal``
context, because every arithmetic step goes through ``app.v1.money`` (which pins
its own working precision). Determinism is the whole point: a risk decision must
be reproducible from the context it saw.

The rules are ordered by :data:`RULES`, matching the plan's normative table
(rule number -> function -> rejection code). The engine that runs them in order
and short-circuits on the first rejection is a separate task; this module only
defines the rules, their codes, and the ordered tuple.

Skip semantics
--------------
Rules 15-22 (the exposure / balance / loss family) and rule 24 (cooldown) are
**skipped -- they return :data:`PASS` -- for an action that strictly decreases
risk**: a ``reduce`` or ``close`` carrying ``is_risk_increasing=False``. A vault
in close-only mode, or in a cooldown, must never be trapped unable to shrink or
exit a position. Rule 25 (:func:`rule_close_only`) is the one rule that rejects a
*risk-increasing* action while the vault is close-only.

Zero-means-unconfigured
------------------------
``VaultRiskLimits`` defaults every numeric cap to ``0``. A cap of ``0`` therefore
reads as *not configured* -> the rule passes. This is documented per rule and is
why a fresh vault with default limits is not accidentally locked to a zero
notional. ``max_leverage`` is the one field whose default is ``1`` (fully
collateralized), so ``max_leverage <= 0`` -- not ``== 0`` alone -- is what reads
as unconfigured there.

Exposure definitions (used by rules 16-19)
------------------------------------------
* *position exposure* of one open position is ``q(|quantity| * mark_price)``
  using the position's own stored mark, so every existing position is valued on
  the same basis.
* *proposed market exposure* is the existing exposure in the intent's market plus
  the proposal's ``notional``.
* *proposed total exposure* is the sum of every open position's exposure plus the
  proposal's ``notional``.
* *leverage* is proposed total exposure divided by NAV.

Boundary convention
-------------------
Every quantitative comparison rejects strictly above the limit: a value exactly
*at* the configured limit passes. Cooldown likewise: an elapsed time exactly
equal to ``cooldown_seconds`` has expired and passes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Callable, Optional

from ..execution.model import slippage_bps
from ..money import add, div, mul, q, sub
from .codes import RiskRejectionCode
from .context import RiskContext


# The actions that add risk, and those that shed it. ``is_risk_increasing`` is
# computed upstream (Task 11) and trusted here, but rule 12 cross-checks it
# against the action so an incoherent pair cannot slip through.
_RISK_INCREASING_ACTIONS = frozenset({"open", "increase"})
_RISK_DECREASING_ACTIONS = frozenset({"reduce", "close"})
_VALID_ACTIONS = _RISK_INCREASING_ACTIONS | _RISK_DECREASING_ACTIONS
_VALID_SIDES = frozenset({"long", "short"})
_VALID_ORDER_TYPES = frozenset({"market", "limit"})

# The scope a runtime key must carry to place orders (see runtime_auth).
_WRITE_SCOPE = "orders:write"

_ZERO = q(Decimal(0))


@dataclass(frozen=True)
class IntentPlan:
    """The normalized, sized trade intent a rule decides on.

    Produced by the orchestration task (Task 11) from a validated request and the
    context; this task only consumes it. It is frozen so a rule cannot mutate it.

    ``is_risk_increasing`` is the load-bearing flag: it is ``True`` for an
    ``open``/``increase`` that adds exposure and ``False`` for a ``reduce``/
    ``close`` that sheds it. Task 11 computes it from the action and the vault's
    current position (a ``reduce`` that would flip the position past flat is a
    risk *increase* and must be flagged ``True``). Here it is trusted, but
    :func:`rule_action_side_valid` rejects a pair that is internally incoherent --
    e.g. ``action="open"`` with ``is_risk_increasing=False`` -- so a mislabeled
    plan cannot silently skip the exposure rules.

    ``now`` is the decision instant, threaded from ``context.now`` by
    orchestration so the plan and the context agree on "now".
    """

    market: str
    action: str
    side: str
    order_type: str
    quantity: Decimal
    notional: Decimal
    limit_price: Optional[Decimal]
    reduce_only: bool
    time_in_force: str
    is_risk_increasing: bool
    now: Optional[datetime]


@dataclass(frozen=True)
class RuleResult:
    """The verdict of one rule.

    ``limit_value`` and ``requested_value`` are populated on every *quantitative*
    rejection (the value the limit allowed, and the value the intent asked for),
    so a caller can render "requested X against limit Y" without re-deriving
    either. Qualitative rejections (paused, stale, not-allowed) leave them
    ``None``.
    """

    passed: bool
    code: Optional[RiskRejectionCode] = None
    message: str = ""
    limit_value: Optional[Decimal] = None
    requested_value: Optional[Decimal] = None


Rule = Callable[[RiskContext, IntentPlan], RuleResult]

#: The single shared passing result. Rules return this constant on success so a
#: pass is a cheap identity, and ``result == PASS`` is a clean success test.
PASS = RuleResult(passed=True)


def _reject(
    code: RiskRejectionCode,
    message: str,
    *,
    limit_value: Optional[Decimal] = None,
    requested_value: Optional[Decimal] = None,
) -> RuleResult:
    return RuleResult(
        passed=False,
        code=code,
        message=message,
        limit_value=limit_value,
        requested_value=requested_value,
    )


def _decreases_risk(plan: IntentPlan) -> bool:
    """A ``reduce``/``close`` that is not (net) risk-increasing sheds risk.

    Such an action is exempt from the exposure/balance/loss rules (15-22) and the
    cooldown (24): a vault must always be able to shrink or exit a position.
    """
    return not plan.is_risk_increasing and plan.action in _RISK_DECREASING_ACTIONS


def _position_exposure(position) -> Decimal:
    """``q(|quantity| * mark_price)`` for one open position, on its stored mark."""
    return q(mul(position.quantity.copy_abs(), position.mark_price))


def _proposed_market_exposure(context: RiskContext, plan: IntentPlan) -> Decimal:
    """Existing exposure in the intent's market plus the proposal's notional."""
    existing = context.positions.get(plan.market)
    base = _position_exposure(existing) if existing is not None else _ZERO
    return q(add(base, plan.notional))


def _proposed_total_exposure(context: RiskContext, plan: IntentPlan) -> Decimal:
    """Sum of every open position's exposure plus the proposal's notional."""
    total = _ZERO
    for position in context.positions.values():
        total = add(total, _position_exposure(position))
    return q(add(total, plan.notional))


# --- 1: schema ------------------------------------------------------------


def rule_schema_valid(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The plan is structurally well-formed. -> ``INVALID_ORDER``.

    Guards the fields every later rule assumes: a non-empty market, a known
    action/side/order-type, a strictly positive quantity and notional, and -- for
    a limit order -- a strictly positive limit price.
    """
    if not plan.market:
        return _reject(RiskRejectionCode.INVALID_ORDER, "intent has no market")
    if plan.action not in _VALID_ACTIONS:
        return _reject(RiskRejectionCode.INVALID_ORDER, f"unknown action {plan.action!r}")
    if plan.side not in _VALID_SIDES:
        return _reject(RiskRejectionCode.INVALID_ORDER, f"unknown side {plan.side!r}")
    if plan.order_type not in _VALID_ORDER_TYPES:
        return _reject(
            RiskRejectionCode.INVALID_ORDER, f"unknown order type {plan.order_type!r}"
        )
    if plan.quantity <= 0:
        return _reject(RiskRejectionCode.INVALID_ORDER, "quantity must be positive")
    if plan.notional <= 0:
        return _reject(RiskRejectionCode.INVALID_ORDER, "notional must be positive")
    if plan.order_type == "limit" and (plan.limit_price is None or plan.limit_price <= 0):
        return _reject(
            RiskRejectionCode.INVALID_ORDER, "limit order requires a positive limit price"
        )
    return PASS


# --- 2: key authenticated -------------------------------------------------


def rule_key_authenticated(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """A principal is present. -> ``INVALID_ORDER`` (defensive).

    Authentication is enforced upstream by the runtime-auth middleware, so in the
    engine this rule always passes when a principal exists; the rejecting branch
    is a defensive guard against a context assembled without one.
    """
    if context.principal is None:
        return _reject(RiskRejectionCode.INVALID_ORDER, "no authenticated principal")
    return PASS


# --- 3: scope present -----------------------------------------------------


def rule_scope_present(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The principal carries the order-write scope. -> ``INVALID_ORDER`` (defensive).

    Scope is enforced upstream; this in-engine guard passes whenever the write
    scope is present and only rejects a principal that reached the engine without
    it.
    """
    scopes = getattr(context.principal, "scopes", None) or frozenset()
    if _WRITE_SCOPE not in scopes:
        return _reject(RiskRejectionCode.INVALID_ORDER, "missing orders:write scope")
    return PASS


# --- 4: deployment running ------------------------------------------------


def rule_deployment_running(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The deployment is in the ``running`` state. -> ``DEPLOYMENT_NOT_RUNNING``."""
    if context.deployment.status != "running":
        return _reject(
            RiskRejectionCode.DEPLOYMENT_NOT_RUNNING,
            f"deployment is {context.deployment.status!r}, not running",
        )
    return PASS


# --- 5: agent not paused --------------------------------------------------


def rule_agent_not_paused(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The agent is not paused. -> ``AGENT_PAUSED``."""
    if context.agent.status == "paused":
        return _reject(RiskRejectionCode.AGENT_PAUSED, "agent is paused")
    return PASS


# --- 6: vault not paused --------------------------------------------------


def rule_vault_not_paused(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The vault is not paused. -> ``VAULT_PAUSED``."""
    if context.vault.status == "paused":
        return _reject(RiskRejectionCode.VAULT_PAUSED, "vault is paused")
    return PASS


# --- 7: idempotency -------------------------------------------------------


def rule_idempotency_valid(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The intent is not a replay of the last recorded one. -> ``DUPLICATE_INTENT``.

    The authoritative duplicate check is the unique index on
    ``(deployment_id, idempotency_key)`` enforced when the intent is persisted --
    a pure rule cannot and must not re-query for it. This in-engine guard is a
    thin coherence check: a normalized intent must be timestamped, and a plan
    whose instant is exactly the last recorded intent's instant is a replay of
    that decision. The engine task will refine this once it threads an explicit
    idempotency signal (see the report's open questions).
    """
    if plan.now is None:
        return _reject(RiskRejectionCode.DUPLICATE_INTENT, "intent is not timestamped")
    if context.last_intent_at is not None and plan.now == context.last_intent_at:
        return _reject(
            RiskRejectionCode.DUPLICATE_INTENT, "intent replays the last recorded instant"
        )
    return PASS


# --- 8: rate limit --------------------------------------------------------


def rule_rate_limit(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """No more than ``max_orders_per_minute`` in the trailing minute. -> ``RATE_LIMIT``.

    ``recent_order_count`` is orders already placed in the trailing 60s. This
    order would be the ``count + 1``-th, so it is rejected once ``count`` has
    reached the limit. ``max_orders_per_minute <= 0`` is unconfigured -> pass.
    """
    limit = context.limits.max_orders_per_minute
    if limit <= 0:
        return PASS
    count = context.recent_order_count
    if count >= limit:
        return _reject(
            RiskRejectionCode.RATE_LIMIT,
            f"{count} orders in the trailing minute, limit {limit}",
            limit_value=q(Decimal(limit)),
            requested_value=q(Decimal(count + 1)),
        )
    return PASS


# --- 9: market data fresh -------------------------------------------------


def rule_market_data_fresh(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The market book is fresh. -> ``STALE_MARKET_DATA``.

    Staleness is classified by the context loader (a boolean gate, no configured
    numeric limit lives in the context), so this rule reads the flag rather than
    re-deriving an age threshold.
    """
    if context.market_is_stale:
        return _reject(
            RiskRejectionCode.STALE_MARKET_DATA,
            f"market data is stale ({context.market_freshness_seconds}s old)",
        )
    return PASS


# --- 10: market allowed ---------------------------------------------------


def rule_market_allowed(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The market is on the allow-list. -> ``MARKET_NOT_ALLOWED``.

    Unlike the other allow-list/limit rules in this module, an empty
    ``allowed_markets`` is **deny-all, not unconfigured**: this deliberately
    matches ``runtime_market_data``'s ``_load_allowed_markets`` /
    ``read_runtime_market_data``, which treat the same ``VaultRiskLimits`` field
    as fail-closed. The trade path must not be more permissive than the market
    data path reading the identical configuration. Both the plan's market and
    each configured entry are compared via ``.strip().upper()`` for the same
    reason: the Phase 2 loader normalizes entries that way before use.
    """
    allowed = {
        market.strip().upper() for market in context.limits.allowed_markets if market
    }
    requested = plan.market.strip().upper() if plan.market else plan.market
    if requested not in allowed:
        return _reject(
            RiskRejectionCode.MARKET_NOT_ALLOWED, f"market {plan.market!r} is not allowed"
        )
    return PASS


# --- 11: order type allowed -----------------------------------------------


def rule_order_type_allowed(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The order type is on the allow-list. -> ``ORDER_TYPE_NOT_ALLOWED``.

    An empty ``allowed_order_types`` list is unconfigured -> every type passes.
    """
    allowed = context.limits.allowed_order_types
    if not allowed:
        return PASS
    if plan.order_type not in allowed:
        return _reject(
            RiskRejectionCode.ORDER_TYPE_NOT_ALLOWED,
            f"order type {plan.order_type!r} is not allowed",
        )
    return PASS


# --- 12: action / side coherence ------------------------------------------


def rule_action_side_valid(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Action, side, and the risk-direction flag are coherent. -> ``INVALID_ORDER``.

    Beyond the enum checks (already covered structurally by rule 1, repeated here
    so the rule stands alone), this rejects an incoherent pairing of ``action``
    with ``is_risk_increasing``: an ``open``/``increase`` that claims not to
    increase risk, or a ``reduce``/``close`` that claims it does not decrease it.
    A mislabeled plan would otherwise slip past the exposure rules via the skip
    path.
    """
    if plan.action not in _VALID_ACTIONS:
        return _reject(RiskRejectionCode.INVALID_ORDER, f"unknown action {plan.action!r}")
    if plan.side not in _VALID_SIDES:
        return _reject(RiskRejectionCode.INVALID_ORDER, f"unknown side {plan.side!r}")
    if plan.action in _RISK_INCREASING_ACTIONS and not plan.is_risk_increasing:
        return _reject(
            RiskRejectionCode.INVALID_ORDER,
            f"action {plan.action!r} must be risk-increasing",
        )
    if plan.action in _RISK_DECREASING_ACTIONS and plan.is_risk_increasing:
        return _reject(
            RiskRejectionCode.INVALID_ORDER,
            f"action {plan.action!r} must not be risk-increasing",
        )
    return PASS


# --- 13: nav available ----------------------------------------------------


def rule_nav_available(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """A positive NAV exists to size and lever against. -> ``INVALID_ORDER``.

    The exposure and leverage rules divide by NAV; a non-positive NAV means the
    vault has no valuation to reason about, which is an invalid state to trade in.
    """
    if context.nav <= 0:
        return _reject(RiskRejectionCode.INVALID_ORDER, "vault NAV is not positive")
    return PASS


# --- 14: positions available ----------------------------------------------


def rule_positions_available(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Position data is present and coherent with the action. -> ``INVALID_ORDER``.

    The positions map must be loaded, and a ``reduce``/``close`` must target a
    market where an open position actually exists -- there is nothing to shrink
    or exit otherwise.
    """
    if context.positions is None:
        return _reject(RiskRejectionCode.INVALID_ORDER, "positions are unavailable")
    if plan.action in _RISK_DECREASING_ACTIONS and plan.market not in context.positions:
        return _reject(
            RiskRejectionCode.INVALID_ORDER,
            f"no open position in {plan.market!r} to {plan.action}",
        )
    return PASS


# --- 15: max order notional -----------------------------------------------


def rule_max_order_notional(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The single order's notional is within cap. -> ``MAX_ORDER_EXCEEDED``.

    Skipped for risk-decreasing actions. ``max_order_notional`` of ``0`` is
    unconfigured -> pass. Exactly at the cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    limit = context.limits.max_order_notional
    if limit <= 0:
        return PASS
    if plan.notional > limit:
        return _reject(
            RiskRejectionCode.MAX_ORDER_EXCEEDED,
            f"order notional {plan.notional} exceeds cap {limit}",
            limit_value=q(limit),
            requested_value=q(plan.notional),
        )
    return PASS


# --- 16: max position -----------------------------------------------------


def rule_max_position(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The resulting position in the intent's market is within cap. -> ``MAX_POSITION_EXCEEDED``.

    Checks the proposed position notional (existing exposure in the market plus
    the proposal) against both the absolute ``max_position_notional`` and the
    NAV-fraction ``max_position_pct_nav`` (a fraction, e.g. ``0.5`` = 50% of NAV).
    Either cap of ``0`` is unconfigured. Skipped for risk-decreasing actions;
    exactly at a cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    proposed = _proposed_market_exposure(context, plan)

    absolute = context.limits.max_position_notional
    if absolute > 0 and proposed > absolute:
        return _reject(
            RiskRejectionCode.MAX_POSITION_EXCEEDED,
            f"position notional {proposed} exceeds cap {absolute}",
            limit_value=q(absolute),
            requested_value=proposed,
        )

    pct = context.limits.max_position_pct_nav
    if pct > 0 and context.nav > 0:
        cap = q(mul(context.nav, pct))
        if proposed > cap:
            return _reject(
                RiskRejectionCode.MAX_POSITION_EXCEEDED,
                f"position notional {proposed} exceeds {pct} of NAV ({cap})",
                limit_value=cap,
                requested_value=proposed,
            )
    return PASS


# --- 17: max market exposure ----------------------------------------------


def rule_max_market_exposure(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Exposure in the intent's market is within its NAV-fraction cap. -> ``MAX_MARKET_EXPOSURE_EXCEEDED``.

    ``max_market_exposure_pct_nav`` is a fraction of NAV; ``0`` is unconfigured.
    Skipped for risk-decreasing actions; exactly at the cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    pct = context.limits.max_market_exposure_pct_nav
    if pct <= 0 or context.nav <= 0:
        return PASS
    exposure = _proposed_market_exposure(context, plan)
    cap = q(mul(context.nav, pct))
    if exposure > cap:
        return _reject(
            RiskRejectionCode.MAX_MARKET_EXPOSURE_EXCEEDED,
            f"market exposure {exposure} exceeds {pct} of NAV ({cap})",
            limit_value=cap,
            requested_value=exposure,
        )
    return PASS


# --- 18: max total exposure -----------------------------------------------


def rule_max_total_exposure(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Total gross exposure is within its NAV-fraction cap. -> ``MAX_TOTAL_EXPOSURE_EXCEEDED``.

    ``max_total_exposure_pct_nav`` is a multiple/fraction of NAV (gross exposure
    may exceed 1.0x); ``0`` is unconfigured. Skipped for risk-decreasing actions;
    exactly at the cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    pct = context.limits.max_total_exposure_pct_nav
    if pct <= 0 or context.nav <= 0:
        return PASS
    exposure = _proposed_total_exposure(context, plan)
    cap = q(mul(context.nav, pct))
    if exposure > cap:
        return _reject(
            RiskRejectionCode.MAX_TOTAL_EXPOSURE_EXCEEDED,
            f"total exposure {exposure} exceeds {pct} of NAV ({cap})",
            limit_value=cap,
            requested_value=exposure,
        )
    return PASS


# --- 19: max leverage -----------------------------------------------------


def rule_max_leverage(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Post-trade leverage is within cap. -> ``MAX_LEVERAGE_EXCEEDED``.

    Leverage is proposed total exposure divided by NAV. ``max_leverage <= 0`` is
    unconfigured. Skipped for risk-decreasing actions; exactly at the cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    limit = context.limits.max_leverage
    if limit <= 0 or context.nav <= 0:
        return PASS
    exposure = _proposed_total_exposure(context, plan)
    leverage = q(div(exposure, context.nav))
    if leverage > limit:
        return _reject(
            RiskRejectionCode.MAX_LEVERAGE_EXCEEDED,
            f"leverage {leverage} exceeds cap {limit}",
            limit_value=q(limit),
            requested_value=leverage,
        )
    return PASS


# --- 20: sufficient collateral --------------------------------------------


def rule_sufficient_collateral(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Cash covers the required collateral. -> ``INSUFFICIENT_BALANCE``.

    Required collateral is the proposal's notional divided by ``max_leverage``,
    or the full notional when ``max_leverage <= 1`` (no leverage available).
    Skipped for risk-decreasing actions; required exactly equal to cash passes.
    """
    if _decreases_risk(plan):
        return PASS
    leverage = context.limits.max_leverage
    if leverage <= 1:
        required = q(plan.notional)
    else:
        required = q(div(plan.notional, leverage))
    if required > context.cash_balance:
        return _reject(
            RiskRejectionCode.INSUFFICIENT_BALANCE,
            f"required collateral {required} exceeds cash {context.cash_balance}",
            limit_value=q(context.cash_balance),
            requested_value=required,
        )
    return PASS


# --- 21: daily loss -------------------------------------------------------


def rule_daily_loss(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """The day's loss is within the configured fraction. -> ``DAILY_LOSS_LIMIT``.

    Loss is ``day_start_nav - nav`` against a cap of ``max_daily_loss_pct`` of the
    day-start NAV (a fraction, e.g. ``0.25`` = 25%). ``0``, or a non-positive
    day-start baseline, is unconfigured. Skipped for risk-decreasing actions so an
    agent can still de-risk after a bad day; loss exactly at the cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    pct = context.limits.max_daily_loss_pct
    if pct <= 0 or context.day_start_nav <= 0:
        return PASS
    loss = q(sub(context.day_start_nav, context.nav))
    cap = q(mul(context.day_start_nav, pct))
    if loss > cap:
        return _reject(
            RiskRejectionCode.DAILY_LOSS_LIMIT,
            f"daily loss {loss} exceeds cap {cap}",
            limit_value=cap,
            requested_value=loss,
        )
    return PASS


# --- 22: drawdown ---------------------------------------------------------


def rule_drawdown(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Drawdown from peak is within the configured fraction. -> ``DRAWDOWN_LIMIT``.

    Drawdown is ``peak_nav - nav`` against a cap of ``max_drawdown_pct`` of the
    peak NAV (a fraction). ``0``, or a non-positive peak, is unconfigured. Skipped
    for risk-decreasing actions; drawdown exactly at the cap passes.
    """
    if _decreases_risk(plan):
        return PASS
    pct = context.limits.max_drawdown_pct
    if pct <= 0 or context.peak_nav <= 0:
        return PASS
    drawdown = q(sub(context.peak_nav, context.nav))
    cap = q(mul(context.peak_nav, pct))
    if drawdown > cap:
        return _reject(
            RiskRejectionCode.DRAWDOWN_LIMIT,
            f"drawdown {drawdown} exceeds cap {cap}",
            limit_value=cap,
            requested_value=drawdown,
        )
    return PASS


# --- 23: slippage ---------------------------------------------------------


def rule_slippage_within_limit(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Modeled slippage is within cap. -> ``SLIPPAGE_TOO_HIGH``.

    Slippage is charged on every order, including closes, so this rule is **not**
    skipped for risk-decreasing actions. The estimate comes from the shared
    execution model (linear-plus-sqrt impact, saturating at 66 bps for any
    filling order and 500 bps for a zero-liquidity market). ``max_slippage_bps``
    of ``0`` is unconfigured; exactly at the cap passes.
    """
    limit = context.limits.max_slippage_bps
    if limit <= 0:
        return PASS
    estimate = slippage_bps(plan.notional, context.market.recent_volume)
    limit_decimal = Decimal(limit)
    if estimate > limit_decimal:
        return _reject(
            RiskRejectionCode.SLIPPAGE_TOO_HIGH,
            f"estimated slippage {estimate} bps exceeds cap {limit} bps",
            limit_value=q(limit_decimal),
            requested_value=q(estimate),
        )
    return PASS


# --- 24: cooldown ---------------------------------------------------------


def rule_cooldown(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """Enough time has passed since the last intent. -> ``COOLDOWN_ACTIVE``.

    **Never blocks a risk-decreasing action** -- a cooldown must not trap an agent
    in a position. ``cooldown_seconds`` of ``0``, or no prior intent, is
    unconfigured. Elapsed time is compared with ``timedelta`` (no float enters the
    decision); elapsed exactly equal to the cooldown has expired and passes.
    """
    if _decreases_risk(plan):
        return PASS
    cooldown = context.limits.cooldown_seconds
    if cooldown <= 0 or context.last_intent_at is None:
        return PASS
    elapsed = context.now - context.last_intent_at
    if elapsed < timedelta(seconds=cooldown):
        elapsed_seconds = elapsed.days * 86400 + elapsed.seconds
        return _reject(
            RiskRejectionCode.COOLDOWN_ACTIVE,
            f"{elapsed_seconds}s since last intent, cooldown {cooldown}s",
            limit_value=q(Decimal(cooldown)),
            requested_value=q(Decimal(elapsed_seconds)),
        )
    return PASS


# --- 25: close only -------------------------------------------------------


def rule_close_only(context: RiskContext, plan: IntentPlan) -> RuleResult:
    """No risk-increasing action while the vault is close-only. -> ``CLOSE_ONLY_MODE``.

    Close-only is set either by the risk-state machine (``state.close_only``) or
    by static configuration (``limits.close_only``). A risk-*decreasing* action is
    always allowed through -- that is the whole point of close-only mode.
    """
    close_only = context.state.close_only or context.limits.close_only
    if close_only and plan.is_risk_increasing:
        reason = context.state.close_only_reason or "configured"
        return _reject(
            RiskRejectionCode.CLOSE_ONLY_MODE,
            f"vault is close-only ({reason}); risk-increasing orders are blocked",
        )
    return PASS


#: The 25 rules in their normative evaluation order. The engine (a later task)
#: walks this tuple and stops at the first rejection.
RULES: tuple[tuple[str, Rule], ...] = (
    ("rule_schema_valid", rule_schema_valid),
    ("rule_key_authenticated", rule_key_authenticated),
    ("rule_scope_present", rule_scope_present),
    ("rule_deployment_running", rule_deployment_running),
    ("rule_agent_not_paused", rule_agent_not_paused),
    ("rule_vault_not_paused", rule_vault_not_paused),
    ("rule_idempotency_valid", rule_idempotency_valid),
    ("rule_rate_limit", rule_rate_limit),
    ("rule_market_data_fresh", rule_market_data_fresh),
    ("rule_market_allowed", rule_market_allowed),
    ("rule_order_type_allowed", rule_order_type_allowed),
    ("rule_action_side_valid", rule_action_side_valid),
    ("rule_nav_available", rule_nav_available),
    ("rule_positions_available", rule_positions_available),
    ("rule_max_order_notional", rule_max_order_notional),
    ("rule_max_position", rule_max_position),
    ("rule_max_market_exposure", rule_max_market_exposure),
    ("rule_max_total_exposure", rule_max_total_exposure),
    ("rule_max_leverage", rule_max_leverage),
    ("rule_sufficient_collateral", rule_sufficient_collateral),
    ("rule_daily_loss", rule_daily_loss),
    ("rule_drawdown", rule_drawdown),
    ("rule_slippage_within_limit", rule_slippage_within_limit),
    ("rule_cooldown", rule_cooldown),
    ("rule_close_only", rule_close_only),
)


__all__ = [
    "IntentPlan",
    "RuleResult",
    "Rule",
    "PASS",
    "RULES",
    "rule_schema_valid",
    "rule_key_authenticated",
    "rule_scope_present",
    "rule_deployment_running",
    "rule_agent_not_paused",
    "rule_vault_not_paused",
    "rule_idempotency_valid",
    "rule_rate_limit",
    "rule_market_data_fresh",
    "rule_market_allowed",
    "rule_order_type_allowed",
    "rule_action_side_valid",
    "rule_nav_available",
    "rule_positions_available",
    "rule_max_order_notional",
    "rule_max_position",
    "rule_max_market_exposure",
    "rule_max_total_exposure",
    "rule_max_leverage",
    "rule_sufficient_collateral",
    "rule_daily_loss",
    "rule_drawdown",
    "rule_slippage_within_limit",
    "rule_cooldown",
    "rule_close_only",
]
