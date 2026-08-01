"""Emergency exit loop (Plan 3 item 6).

Drives bounded reduce-only exits using the committed quorum state machine and
the shared emergency planner. It operates independently of the public API and
normal workers: it calls the isolated signer, reads authoritative venue state,
and persists every attempt. When safe pricing or signing is unavailable it does
NOT guess — it remains ``EMERGENCY_EXIT_INCOMPLETE``, schedules another attempt,
and resumes only after authoritative data and controls recover. It never bypasses
the signing controls and never submits while an earlier order is UNKNOWN.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from purp_trading_core import RULESET_VERSION
from purp_trading_core.emergency import (
    EmergencyExitInput,
    EmergencyExitPlan,
    plan_emergency_exit,
)

_BASE_RETRY_MS = 500
_MAX_RETRY_MS = 30000


class ExitStatus:
    COMPLETE = "COMPLETE"           # confirmed flat
    INCOMPLETE = "EMERGENCY_EXIT_INCOMPLETE"
    BLOCKED = "BLOCKED"             # cannot act safely; will retry


@dataclass(frozen=True, slots=True)
class ExitContext:
    reconciled_position: Decimal
    normal_slippage_bps: Decimal
    max_emergency_slippage_bps: Decimal
    attempt_number: int
    reference_price: Decimal
    size_decimals: int
    price_decimals: int
    book_is_fresh: bool
    signer_available: bool
    unknown_order_outstanding: bool
    prior_partial_fill: bool = False


@dataclass(frozen=True, slots=True)
class ExitStepResult:
    status: str
    plan: EmergencyExitPlan | None
    retry_delay_ms: int
    reason: str


class _Meta:
    def __init__(self, size_decimals: int, price_decimals: int) -> None:
        self.size_decimals = size_decimals
        self.price_decimals = price_decimals


def _backoff(attempt: int) -> int:
    return min(_MAX_RETRY_MS, _BASE_RETRY_MS * (2 ** min(attempt, 6)))


def plan_next_exit(ctx: ExitContext) -> ExitStepResult:
    """Decide the next emergency-exit action. Pure and deterministic.

    - flat position -> COMPLETE (no plan).
    - an earlier UNKNOWN order -> BLOCKED (never submit while UNKNOWN); retry.
    - signer unavailable -> BLOCKED (never bypass signing); retry.
    - stale book -> BLOCKED (never trade on stale pricing); retry.
    - otherwise -> INCOMPLETE with a bounded reduce-only plan to submit.
    """
    if ctx.reconciled_position == 0:
        return ExitStepResult(ExitStatus.COMPLETE, None, 0, "flat")
    if ctx.unknown_order_outstanding:
        return ExitStepResult(ExitStatus.BLOCKED, None, _backoff(ctx.attempt_number),
                              "unknown order outstanding; reconcile before flattening")
    if not ctx.signer_available:
        return ExitStepResult(ExitStatus.BLOCKED, None, _backoff(ctx.attempt_number),
                              "signer unavailable; never bypass signing")
    if not ctx.book_is_fresh:
        return ExitStepResult(ExitStatus.BLOCKED, None, _backoff(ctx.attempt_number),
                              "stale order book; never submit on stale pricing")

    plan = plan_emergency_exit(
        EmergencyExitInput(
            remaining_position=ctx.reconciled_position,
            normal_slippage_bps=ctx.normal_slippage_bps,
            max_emergency_slippage_bps=ctx.max_emergency_slippage_bps,
            attempt_number=ctx.attempt_number,
            reference_price=ctx.reference_price,
            market_meta=_Meta(ctx.size_decimals, ctx.price_decimals),
            prior_partial_fill=ctx.prior_partial_fill,
            book_is_fresh=ctx.book_is_fresh,
        )
    )
    if plan is None:
        return ExitStepResult(ExitStatus.COMPLETE, None, 0, "no plan (flat)")
    # The ceiling is re-enforced by the planner AND (independently) by the signer.
    assert plan.slippage_bps <= ctx.max_emergency_slippage_bps
    return ExitStepResult(ExitStatus.INCOMPLETE, plan, _backoff(ctx.attempt_number),
                          "bounded reduce-only exit prepared")


RULESET = RULESET_VERSION
