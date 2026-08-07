"""Per-agent high-water-mark performance-fee accounting (Plan 4).

Pure, Decimal-only. Both the API (early/UX evaluation) and the authoritative
accounting job compute fees identically through these functions, and every fee
event records :data:`ACCOUNTING_RULESET_VERSION`.

Rules (approved Plan 4 spec):

- The performance fee is **10%** of fee-eligible net realized profit above a
  **cash-flow-adjusted per-agent high-water mark**.
- **Deposits are never profit**; **withdrawals never erase losses or reset the
  HWM**; **unrealized PnL is not fee-eligible**; the 20 USDG creation fee is not
  trading performance; **losses must be fully recovered before another fee
  accrues** (the HWM is sticky and the eligible amount is floored at zero).
- Fees are computed only from **authoritative finalized realization inputs**.

``adjusted realized performance`` (cumulative, per agent) is:

    realized_pnl
    + funding_received  - funding_paid
    - maker_taker_fees  - venue_trading_costs  - other_execution_costs
    - prior_performance_fees        (settled fees only; prevents double charging)
    + fee_refunds       + accounting_corrections
    - external_cash_inflows  + external_cash_outflows   (cash-flow normalization)

The normalization terms are non-zero **only** when the realized figure was
equity-derived (i.e. it already included a deposit/withdrawal); for fill-based
realized PnL they are zero, which is why a deposit or withdrawal never changes
the fee. The fee for a realization event is::

    cumulative = adjusted_realized_performance(components)
    fee_eligible_profit = max(0, cumulative - hwm_prev)
    performance_fee = quantize_down(rate * fee_eligible_profit)
    hwm_new = max(hwm_prev, cumulative)      # only rises, at realization

``prior_performance_fees`` must contain **only already-settled** fees, never the
fee being computed, so the calculation is not circular.
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from decimal import Decimal, ROUND_DOWN

# Bump on ANY change to the fee formula, rate, or normalization rules. Recorded
# on every fee event so the enforcing accounting rules are auditable.
ACCOUNTING_RULESET_VERSION = "1.0.0"

PERFORMANCE_FEE_RATE = Decimal("0.10")

# Money scale for quantization (matches the persistence PreciseNumeric scale).
_MONEY_SCALE = Decimal("0.000000000000000001")  # 18 dp


@dataclass(frozen=True, slots=True)
class PerformanceComponents:
    """Cumulative-to-date accounting components for one agent subaccount.

    ``realized_pnl`` and ``accounting_corrections`` are signed. All other fields
    are non-negative magnitudes; the formula applies their sign.
    """

    realized_pnl: Decimal
    funding_received: Decimal
    funding_paid: Decimal
    maker_taker_fees: Decimal
    venue_trading_costs: Decimal
    other_execution_costs: Decimal
    prior_performance_fees: Decimal
    fee_refunds: Decimal
    accounting_corrections: Decimal
    external_cash_inflows: Decimal
    external_cash_outflows: Decimal

    _SIGNED = frozenset({"realized_pnl", "accounting_corrections"})

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if not isinstance(value, Decimal) or isinstance(value, bool):
                raise TypeError(f"{f.name} must be Decimal, got {type(value).__name__}")
            if f.name not in self._SIGNED and value < 0:
                raise ValueError(f"{f.name} must be a non-negative magnitude")


@dataclass(frozen=True, slots=True)
class FeeComputation:
    """The deterministic result of one realization fee computation."""

    cumulative_performance: Decimal
    fee_eligible_profit: Decimal
    performance_fee: Decimal
    hwm_new: Decimal
    ruleset_version: str


def adjusted_realized_performance(c: PerformanceComponents) -> Decimal:
    """Cumulative cash-flow-adjusted realized performance (see module docstring)."""
    return (
        c.realized_pnl
        + c.funding_received
        - c.funding_paid
        - c.maker_taker_fees
        - c.venue_trading_costs
        - c.other_execution_costs
        - c.prior_performance_fees
        + c.fee_refunds
        + c.accounting_corrections
        - c.external_cash_inflows
        + c.external_cash_outflows
    )


def _quantize_down(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_SCALE, rounding=ROUND_DOWN)


def compute_fee_event(
    *,
    components: PerformanceComponents,
    hwm_prev: Decimal,
    rate: Decimal = PERFORMANCE_FEE_RATE,
) -> FeeComputation:
    """Compute the performance fee and new HWM for one realization event.

    ``hwm_prev`` is the last settled high-water mark for this agent subaccount.
    The fee is floored at zero (losses must be recovered first) and the HWM only
    ever rises.
    """
    if not isinstance(hwm_prev, Decimal) or isinstance(hwm_prev, bool):
        raise TypeError("hwm_prev must be Decimal")
    if not isinstance(rate, Decimal) or isinstance(rate, bool):
        raise TypeError("rate must be Decimal")

    cumulative = adjusted_realized_performance(components)
    eligible = cumulative - hwm_prev
    if eligible < 0:
        eligible = Decimal(0)
    fee = _quantize_down(rate * eligible)
    hwm_new = cumulative if cumulative > hwm_prev else hwm_prev
    return FeeComputation(
        cumulative_performance=cumulative,
        fee_eligible_profit=eligible,
        performance_fee=fee,
        hwm_new=hwm_new,
        ruleset_version=ACCOUNTING_RULESET_VERSION,
    )
