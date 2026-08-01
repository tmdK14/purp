"""Shared order-risk evaluator (Plan 3 Task 2).

A single pure, ``Decimal``-only function -- :func:`evaluate_order` -- decides
whether one order intent may proceed under an agent's live risk mandate and the
current operational context. BOTH sides must reach the identical verdict: the
API evaluates early (for UX and to short-circuit doomed orders) and the isolated
signer re-evaluates authoritatively before signing. They therefore call this same
function against the same :data:`~purp_trading_core.RULESET_VERSION`, so a
decision is reproducible and auditable from the :class:`RiskInput` it saw.

The evaluator performs **no I/O, no DB access, and no clock reading**. Every
money/quantity field is a :class:`decimal.Decimal`; ``float`` is rejected at
construction so a lossy 64-bit value can never enter an enforcement path. The
live-domain assembler that turns database rows into a :class:`RiskInput` lives on
the API side (``app.trading.risk.context_adapter``) and is deliberately kept out
of this dependency-light package.

Rule ordering
-------------
Hard state gates run first (revoked, halted, outstanding UNKNOWN order, stale
reconciliation), then structural checks (order type, price, market allow-list),
then the mandate/exposure limits. :func:`evaluate_order` returns the **first**
failing :class:`~purp_trading_core.codes.RejectionCode`, or ``None`` when the
order is allowed.

Risk direction
--------------
``is_risk_increasing`` is the load-bearing flag. A risk-*decreasing* order (a
reduce-only exit) must never be trapped by an exposure or balance cap: it sheds
risk. Such an order therefore skips the eligibility/notification gates and every
exposure/leverage/margin/open-positions/loss/drawdown limit, but it still runs
the structural checks and the reduce-only reversal guard so it can never flip or
over-shoot a position.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal

from .codes import RejectionCode
from .mandate import MandateSpec

__all__ = ["RiskInput", "evaluate_order"]

#: The single order type permitted in V1 (mirrors the execution port).
_PERMITTED_ORDER_TYPE = "marketable_limit"

#: Allowed order sides.
_SIDES = frozenset({"buy", "sell"})

#: Allowed execution modes.
_EXECUTION_MODES = frozenset({"normal", "emergency"})

#: Fields that carry money/quantity and therefore must never be ``float``.
_DECIMAL_FIELDS: tuple[str, ...] = (
    "quantity",
    "limit_price",
    "slippage_bps",
    "expected_pre_position",
    "max_post_position",
    "effective_leverage",
    "effective_position_notional",
    "effective_order_notional",
    "effective_total_margin",
    "current_market_position",
    "deployed_margin",
    "nav",
    "day_start_nav",
    "peak_nav",
)


@dataclass(frozen=True, slots=True)
class RiskInput:
    """Everything :func:`evaluate_order` needs to decide one order.

    All monetary/quantity fields are exact :class:`~decimal.Decimal`; ``float``
    (and ``bool`` in a Decimal slot) is rejected in :meth:`__post_init__` so a
    lossy value can never reach an enforcement comparison. Signed position fields
    follow the long-positive / short-negative convention.
    """

    # --- order parameters ------------------------------------------------
    market: str
    side: str
    order_type: str
    reduce_only: bool
    quantity: Decimal
    limit_price: Decimal
    slippage_bps: Decimal
    expected_pre_position: Decimal  # signed
    max_post_position: Decimal  # magnitude cap, >= 0
    execution_mode: str  # 'normal' | 'emergency'

    # --- governing mandate ----------------------------------------------
    mandate: MandateSpec

    # --- effective (min-governing-layer) limits --------------------------
    effective_leverage: Decimal
    effective_position_notional: Decimal
    effective_order_notional: Decimal
    effective_total_margin: Decimal

    # --- account / market context ---------------------------------------
    current_market_position: Decimal  # signed, this market
    open_positions_count: int
    deployed_margin: Decimal
    nav: Decimal
    day_start_nav: Decimal
    peak_nav: Decimal

    # --- operational state gates ----------------------------------------
    halted: bool
    revoked: bool
    reconciliation_fresh: bool
    unknown_orders_present: bool
    market_is_stale: bool
    eligibility_ok: bool
    notification_ready: bool
    is_risk_increasing: bool

    def __post_init__(self) -> None:
        for name in _DECIMAL_FIELDS:
            value = getattr(self, name)
            if isinstance(value, bool) or isinstance(value, float):
                raise TypeError(
                    f"{name} must be a decimal.Decimal, not "
                    f"{type(value).__name__} (floats/bools are forbidden for "
                    "money/quantity fields)"
                )
            if not isinstance(value, Decimal):
                raise TypeError(f"{name} must be a decimal.Decimal")
        if self.side not in _SIDES:
            raise ValueError(f"side must be one of {sorted(_SIDES)!r}")
        if self.execution_mode not in _EXECUTION_MODES:
            raise ValueError(
                f"execution_mode must be one of {sorted(_EXECUTION_MODES)!r}"
            )
        if not isinstance(self.mandate, MandateSpec):
            raise TypeError("mandate must be a MandateSpec")


def _signed_quantity(inp: RiskInput) -> Decimal:
    """The order's signed size: positive for a buy, negative for a sell."""
    return inp.quantity if inp.side == "buy" else -inp.quantity


def evaluate_order(inp: RiskInput) -> RejectionCode | None:
    """Return the first failing :class:`RejectionCode`, or ``None`` if allowed.

    Checks run in the normative order documented in the module docstring: state
    gates, then structural checks, then mandate/exposure limits. Risk-decreasing
    orders skip the eligibility/notification gates and every exposure/limit check
    but still run the structural checks and the reduce-only reversal guard.
    """
    increasing = inp.is_risk_increasing

    # --- 1: hard agent-state gates --------------------------------------
    if inp.revoked:
        return RejectionCode.AGENT_REVOKED
    if inp.halted:
        return RejectionCode.AGENT_HALTED

    # --- 2: an outstanding UNKNOWN order blocks NEW / increasing exposure -
    # A reduce-only exit is allowed to proceed so the agent can shed risk.
    if inp.unknown_orders_present and increasing:
        return RejectionCode.UNKNOWN_ORDER_OUTSTANDING

    # --- 3: stale reconciliation blocks risk-increasing orders -----------
    if not inp.reconciliation_fresh and increasing:
        return RejectionCode.RECONCILIATION_STALE

    # --- 4: stale market data --------------------------------------------
    # Intentionally NOT enforced here: codes.py has no STALE_MARKET code and
    # reusing RECONCILIATION_STALE would be semantically wrong. Stale market
    # data is a halt-trigger concern (it should move the agent to HALTED, which
    # then trips gate 1), not a per-order rejection. ``market_is_stale`` is kept
    # on RiskInput as context for that layer.

    # --- 5: order type ---------------------------------------------------
    if inp.order_type != _PERMITTED_ORDER_TYPE:
        return RejectionCode.UNSUPPORTED_ORDER_TYPE

    # --- 6: price --------------------------------------------------------
    if inp.limit_price <= 0:
        return RejectionCode.INVALID_PRICE

    # --- 7: market allow-list -------------------------------------------
    if inp.market not in inp.mandate.permitted_markets:
        return RejectionCode.MARKET_NOT_ALLOWED

    # --- 8: eligibility (risk-increasing only) --------------------------
    if increasing and not inp.eligibility_ok:
        return RejectionCode.ELIGIBILITY_FAILED

    # --- 9: notification readiness (risk-increasing only) ---------------
    if increasing and not inp.notification_ready:
        return RejectionCode.NOTIFICATION_NOT_READY

    # --- 10: reduce-only reversal guard / non-reduce-only exit ----------
    if inp.reduce_only:
        if inp.side == "sell":
            if inp.expected_pre_position <= 0 or inp.quantity > inp.expected_pre_position:
                return RejectionCode.REDUCE_ONLY_REVERSAL
        else:  # buy
            if inp.expected_pre_position >= 0 or inp.quantity > -inp.expected_pre_position:
                return RejectionCode.REDUCE_ONLY_REVERSAL
    elif not increasing:
        # An exit / reduce must be flagged reduce_only; a plain order that
        # claims to shed risk is incoherent and rejected.
        return RejectionCode.NON_REDUCE_ONLY_EXIT

    # --- 11: slippage ceiling (charged on every order, including exits) --
    ceiling = (
        inp.mandate.normal_slippage_bps
        if inp.execution_mode == "normal"
        else inp.mandate.max_emergency_slippage_bps
    )
    if inp.slippage_bps > ceiling:
        return RejectionCode.SLIPPAGE_TOO_HIGH

    # A risk-decreasing exit sheds risk: it must never be trapped by an
    # exposure / margin / balance limit, so it stops here.
    if not increasing:
        return None

    order_notional = inp.quantity * inp.limit_price

    # --- 12: single-order notional (0 = unconfigured) -------------------
    if inp.effective_order_notional > 0 and order_notional > inp.effective_order_notional:
        return RejectionCode.MAX_ORDER_NOTIONAL_EXCEEDED

    # --- 13: post-trade position magnitude / notional -------------------
    post_position = inp.expected_pre_position + _signed_quantity(inp)
    post_magnitude = abs(post_position)
    if post_magnitude > inp.max_post_position:
        return RejectionCode.MAX_POSITION_EXCEEDED
    if (
        inp.effective_position_notional > 0
        and post_magnitude * inp.limit_price > inp.effective_position_notional
    ):
        return RejectionCode.MAX_POSITION_EXCEEDED

    # --- 14: leverage (proposed total exposure / NAV <= effective cap) --
    # Proxy proposed total exposure as already-deployed margin plus this order's
    # notional, mirroring V1 ``rule_max_leverage`` (total_exposure / nav).
    proposed_exposure = inp.deployed_margin + order_notional
    if inp.effective_leverage > 0 and inp.nav > 0:
        leverage = proposed_exposure / inp.nav
        if leverage > inp.effective_leverage:
            return RejectionCode.MAX_LEVERAGE_EXCEEDED

    # --- 15: total deployed margin (0 = unconfigured) -------------------
    deployed_after = inp.deployed_margin + order_notional
    if inp.effective_total_margin > 0 and deployed_after > inp.effective_total_margin:
        return RejectionCode.MAX_TOTAL_MARGIN_EXCEEDED

    # --- 16: max open positions (only when opening a NEW market) --------
    if (
        inp.current_market_position == 0
        and inp.open_positions_count + 1 > inp.mandate.max_open_positions
    ):
        return RejectionCode.MAX_OPEN_POSITIONS_EXCEEDED

    # --- 17: absolute daily-loss halt (0 = unconfigured) ----------------
    if inp.mandate.daily_loss_halt > 0 and (
        inp.day_start_nav - inp.nav
    ) >= inp.mandate.daily_loss_halt:
        return RejectionCode.DAILY_LOSS_HALT

    # --- 18: absolute drawdown halt (0 = unconfigured) ------------------
    if inp.mandate.max_drawdown > 0 and (
        inp.peak_nav - inp.nav
    ) >= inp.mandate.max_drawdown:
        return RejectionCode.DRAWDOWN_HALT

    return None


# Sanity: keep the Decimal-field guard list in step with the dataclass so a new
# money field cannot be added without a float guard.
assert set(_DECIMAL_FIELDS) <= {f.name for f in fields(RiskInput)}
