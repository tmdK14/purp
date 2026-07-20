"""Deterministic pre-trade risk checks.

This is the layer §2 means by "the AI cannot bypass hard risk controls". No
model output reaches it, and nothing here consults one. A proposal arrives as
numbers; every check either passes or returns a reason, and the reasons are
recorded on the decision so a refusal is as inspectable as a fill.

Checks are ordered cheapest-and-most-absolute first: a killed deployment or a
breached loss limit short-circuits before anything computes sizing. The order
also means the *first* reason reported is the most fundamental one, which is
what a user wants to read.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..schemas.strategy_spec import Direction, StrategySpec

# Absolute platform ceilings, applied on top of whatever the spec says. These
# duplicate route_validator's caps deliberately: validation happens once at
# approval, this happens on every single order. A bug that let an over-limit
# spec through approval must still not be able to trade.
HARD_MAX_LEVERAGE = 10.0
HARD_MAX_POSITION_FRACTION = 0.50
HARD_MAX_GROSS_EXPOSURE = 10.0


@dataclass
class RiskCheck:
    name: str
    passed: bool
    detail: str = ""
    value: Optional[float] = None
    limit: Optional[float] = None

    def as_dict(self) -> dict:
        return {
            "name": self.name, "passed": self.passed, "detail": self.detail,
            "value": self.value, "limit": self.limit,
        }


@dataclass
class RiskVerdict:
    approved: bool
    size_usd: float = 0.0
    checks: list[RiskCheck] = field(default_factory=list)
    rejection_reason: str = ""
    # Set when the breach should stop the whole deployment, not just this order.
    halt: bool = False
    halt_reason: str = ""

    def as_list(self) -> list[dict]:
        return [check.as_dict() for check in self.checks]


@dataclass
class PortfolioState:
    equity_usd: float
    day_start_equity_usd: float
    peak_equity_usd: float
    # symbol -> gross notional currently open
    open_positions: dict[str, float] = field(default_factory=dict)
    last_closed_at: dict[str, datetime] = field(default_factory=dict)

    @property
    def gross_exposure_usd(self) -> float:
        return sum(abs(v) for v in self.open_positions.values())


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def check_entry(
    spec: StrategySpec,
    state: PortfolioState,
    *,
    symbol: str,
    side: str,
    now: datetime,
    data_age_seconds: Optional[float] = None,
    max_data_age_seconds: Optional[float] = None,
) -> RiskVerdict:
    """Decide whether an entry may proceed, and at what size."""
    checks: list[RiskCheck] = []

    def reject(reason: str, halt: bool = False, halt_reason: str = "") -> RiskVerdict:
        return RiskVerdict(
            approved=False, checks=checks, rejection_reason=reason,
            halt=halt, halt_reason=halt_reason or reason,
        )

    # --- Absolute stops, before anything else --------------------------------

    drawdown = (
        (state.peak_equity_usd - state.equity_usd) / state.peak_equity_usd
        if state.peak_equity_usd > 0
        else 0.0
    )
    passed = drawdown < spec.portfolio.max_drawdown_pct
    checks.append(RiskCheck(
        "max_drawdown", passed,
        f"drawdown {drawdown:.2%} against a {spec.portfolio.max_drawdown_pct:.0%} limit",
        round(drawdown, 6), spec.portfolio.max_drawdown_pct,
    ))
    if not passed:
        return reject(
            f"maximum drawdown breached ({drawdown:.2%} of peak equity)",
            halt=True,
        )

    daily_loss = (
        (state.day_start_equity_usd - state.equity_usd) / state.day_start_equity_usd
        if state.day_start_equity_usd > 0
        else 0.0
    )
    passed = daily_loss < spec.portfolio.max_daily_loss_pct
    checks.append(RiskCheck(
        "max_daily_loss", passed,
        f"down {daily_loss:.2%} today against a {spec.portfolio.max_daily_loss_pct:.0%} limit",
        round(daily_loss, 6), spec.portfolio.max_daily_loss_pct,
    ))
    if not passed:
        return reject(f"daily loss limit reached ({daily_loss:.2%})", halt=True)

    # --- Data freshness ------------------------------------------------------
    #
    # Trading on data you cannot date is the failure this refuses outright.

    if data_age_seconds is not None and max_data_age_seconds is not None:
        passed = data_age_seconds <= max_data_age_seconds
        checks.append(RiskCheck(
            "data_freshness", passed,
            f"data is {data_age_seconds:.0f}s old, limit {max_data_age_seconds:.0f}s",
            round(data_age_seconds, 2), max_data_age_seconds,
        ))
        if not passed:
            return reject(
                f"required data is stale ({data_age_seconds:.0f}s old, "
                f"limit {max_data_age_seconds:.0f}s)"
            )

    # --- Direction -----------------------------------------------------------

    allowed = (
        (side == "long" and spec.portfolio.direction in {Direction.long_only, Direction.long_short})
        or (side == "short" and spec.portfolio.direction in {Direction.short_only, Direction.long_short})
    )
    checks.append(RiskCheck(
        "direction_allowed", allowed,
        f"{side} under {spec.portfolio.direction.value}",
    ))
    if not allowed:
        return reject(f"{side} entries are not permitted by this route's direction setting")

    # --- Duplicate and cooldown ---------------------------------------------

    already_open = symbol in state.open_positions and state.open_positions[symbol] != 0
    checks.append(RiskCheck(
        "no_duplicate_position", not already_open,
        # The detail must agree with the verdict. A passing check reading
        # "ETH already open" contradicts its own tick.
        f"{symbol} already open" if already_open else f"no open position in {symbol}",
    ))
    if already_open:
        return reject(f"a position in {symbol} is already open")

    if spec.portfolio.cooldown_seconds and symbol in state.last_closed_at:
        elapsed = (now - _aware(state.last_closed_at[symbol])).total_seconds()
        passed = elapsed >= spec.portfolio.cooldown_seconds
        checks.append(RiskCheck(
            "cooldown", passed,
            f"{elapsed:.0f}s since the last {symbol} exit, cooldown {spec.portfolio.cooldown_seconds}s",
            round(elapsed, 2), float(spec.portfolio.cooldown_seconds),
        ))
        if not passed:
            return reject(
                f"{symbol} is in cooldown for another "
                f"{spec.portfolio.cooldown_seconds - elapsed:.0f}s"
            )

    # --- Concurrency ---------------------------------------------------------

    open_count = sum(1 for v in state.open_positions.values() if v)
    passed = open_count < spec.portfolio.max_concurrent_positions
    checks.append(RiskCheck(
        "max_concurrent_positions", passed,
        f"{open_count} open against a limit of {spec.portfolio.max_concurrent_positions}",
        float(open_count), float(spec.portfolio.max_concurrent_positions),
    ))
    if not passed:
        return reject(
            f"already holding the maximum of {spec.portfolio.max_concurrent_positions} positions"
        )

    # --- Sizing --------------------------------------------------------------
    #
    # Each cap narrows the size rather than rejecting outright, so a constrained
    # order still trades at a permitted size. Only a size that rounds to nothing
    # is a rejection.

    leverage = min(spec.sizing.max_leverage, HARD_MAX_LEVERAGE)
    fraction = min(
        spec.sizing.fraction,
        spec.portfolio.max_position_per_market,
        HARD_MAX_POSITION_FRACTION,
    )
    size = state.equity_usd * fraction * leverage
    checks.append(RiskCheck(
        "position_sizing", True,
        f"{fraction:.2%} of ${state.equity_usd:,.0f} at {leverage:g}x",
        round(size, 2), None,
    ))

    gross_cap = state.equity_usd * min(spec.portfolio.max_gross_exposure, HARD_MAX_GROSS_EXPOSURE)
    headroom = gross_cap - state.gross_exposure_usd
    constrained = min(size, max(0.0, headroom))
    passed = constrained > 0
    checks.append(RiskCheck(
        "max_gross_exposure", passed,
        f"${state.gross_exposure_usd:,.0f} open, cap ${gross_cap:,.0f}, "
        f"headroom ${max(0.0, headroom):,.0f}",
        round(state.gross_exposure_usd, 2), round(gross_cap, 2),
    ))
    if not passed:
        return reject("gross exposure limit reached; no headroom for another position")

    if constrained < size:
        checks.append(RiskCheck(
            "size_reduced", True,
            f"reduced from ${size:,.0f} to ${constrained:,.0f} to stay within gross exposure",
            round(constrained, 2), round(size, 2),
        ))

    # A dust-sized order costs fees and achieves nothing.
    if constrained < 1.0:
        checks.append(RiskCheck("minimum_size", False, f"${constrained:.2f} is below $1"))
        return reject("permitted position size is below the minimum worth trading")

    return RiskVerdict(approved=True, size_usd=round(constrained, 2), checks=checks)


def check_exit(spec: StrategySpec, state: PortfolioState, *, symbol: str) -> RiskVerdict:
    """Exits are permitted whenever a position exists.

    Deliberately permissive: a risk control that could block an exit would be
    able to trap the agent in a losing position, which is the opposite of what
    these limits are for.
    """
    open_size = state.open_positions.get(symbol, 0.0)
    check = RiskCheck("position_exists", bool(open_size), f"{symbol} size ${open_size:,.0f}")
    if not open_size:
        return RiskVerdict(
            approved=False, checks=[check], rejection_reason=f"no open position in {symbol}"
        )
    return RiskVerdict(approved=True, size_usd=abs(open_size), checks=[check])


def should_halt(spec: StrategySpec, state: PortfolioState) -> tuple[bool, str]:
    """Portfolio-level shutdown check, run each cycle regardless of signals.

    Separate from `check_entry` because a breach must stop the deployment even
    on a cycle where nothing wanted to trade — otherwise a quiet agent could sit
    past its drawdown limit indefinitely.
    """
    if state.peak_equity_usd > 0:
        drawdown = (state.peak_equity_usd - state.equity_usd) / state.peak_equity_usd
        if drawdown >= spec.portfolio.max_drawdown_pct:
            return True, f"maximum drawdown breached ({drawdown:.2%})"
    if state.day_start_equity_usd > 0:
        daily = (state.day_start_equity_usd - state.equity_usd) / state.day_start_equity_usd
        if daily >= spec.portfolio.max_daily_loss_pct:
            return True, f"daily loss limit reached ({daily:.2%})"
    return False, ""
