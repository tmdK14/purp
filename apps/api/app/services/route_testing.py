"""Simulate a compiled route over collected history.

The single most important rule in this file:

    A signal computed from bar `i` is filled at bar `i+1`.

Every backtest that flatters itself does so by breaking that rule — deciding on
a bar's close and then filling at that same close, which is a price you could
not have traded at when the decision was made. The compiler already guarantees
no rule reads past index `i`; this module completes the guard by settling the
fill on the following bar and charging fees, slippage, and funding against it.

Two levels of historical backtest are implemented here (the runtime's older
forward paper testing surface was removed and is never reintroduced).

* `historical` — evaluate the rules over the bars we have.
* `replay`     — the same walk, but a bar is usable only if the data it needs
                 was actually *observed* by that time. Snapshots backfilled
                 later are excluded, so a replay result reflects what the agent
                 could genuinely have known.

Every result reports which method produced it, and its data coverage, because a
strong return computed over 12 hours of thin history is not a result.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from sqlmodel import Session, select

from ..models import (
    AgentRouteVersion, Market, MarketSnapshot, RouteTest, StrategyAgent,
    TrackedWallet, Venue as VenueModel, WalletPositionSnapshot, utcnow,
)
from ..schemas.strategy_spec import DataSource, Direction, StrategySpec, Timeframe
from .strategy_compiler import Bar, CompiledStrategy, Evaluation, compile_spec

TESTER_VERSION = "route-tester-v1"

_TIMEFRAME_SECONDS: dict[Timeframe, int] = {
    Timeframe.m1: 60, Timeframe.m5: 300, Timeframe.m15: 900,
    Timeframe.h1: 3600, Timeframe.h4: 14400, Timeframe.d1: 86400,
}


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@dataclass
class Trade:
    symbol: str
    side: str
    entry_at: datetime
    entry_price: float
    exit_at: Optional[datetime] = None
    exit_price: Optional[float] = None
    size_usd: float = 0.0
    fees_usd: float = 0.0
    funding_usd: float = 0.0
    slippage_usd: float = 0.0
    gross_pnl_usd: float = 0.0
    net_pnl_usd: float = 0.0
    exit_reason: str = ""
    entry_rules: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "symbol": self.symbol, "side": self.side,
            "entry_at": self.entry_at.isoformat(),
            "entry_price": round(self.entry_price, 8),
            "exit_at": self.exit_at.isoformat() if self.exit_at else None,
            "exit_price": round(self.exit_price, 8) if self.exit_price else None,
            "size_usd": round(self.size_usd, 2),
            "fees_usd": round(self.fees_usd, 4),
            "funding_usd": round(self.funding_usd, 4),
            "slippage_usd": round(self.slippage_usd, 4),
            "net_pnl_usd": round(self.net_pnl_usd, 4),
            "gross_pnl_usd": round(self.gross_pnl_usd, 4),
            "exit_reason": self.exit_reason,
            "entry_rules": list(self.entry_rules),
        }


@dataclass
class TestResult:
    test_type: str
    bars: int
    period_start: Optional[datetime] = None
    period_end: Optional[datetime] = None
    net_return_pct: float = 0.0
    gross_return_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    risk_adjusted_return: float = 0.0
    trade_count: int = 0
    win_rate: Optional[float] = None
    fees_usd: float = 0.0
    funding_usd: float = 0.0
    slippage_usd: float = 0.0
    data_coverage: float = 0.0
    test_confidence: float = 0.0
    failure_cases: list[str] = field(default_factory=list)
    equity_curve: list[dict] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    cost_model: str = ""


# ---- Bar construction -------------------------------------------------------


def _resample(snapshots: Sequence[MarketSnapshot], seconds: int) -> list[MarketSnapshot]:
    """Take the last snapshot in each bucket — the bar's closing observation."""
    buckets: dict[int, MarketSnapshot] = {}
    for snap in snapshots:
        key = int(_aware(snap.timestamp).timestamp()) // seconds
        existing = buckets.get(key)
        if existing is None or _aware(snap.timestamp) >= _aware(existing.timestamp):
            buckets[key] = snap
    return [buckets[k] for k in sorted(buckets)]


def _wallet_exposure_series(
    session: Session, coin: str, replay: bool
) -> list[tuple[datetime, float, float]]:
    """Net tracked-wallet exposure in `coin` over time.

    In replay mode the series is keyed on `timestamp` — when Purp *observed* the
    position — rather than on the venue's event time. Using the event time would
    hand the simulation information that only arrived later, which is precisely
    the bias this mode exists to remove.
    """
    rows = session.exec(
        select(WalletPositionSnapshot)
        .where(WalletPositionSnapshot.coin == coin.upper())
        .order_by(WalletPositionSnapshot.timestamp.asc())
    ).all()
    out: list[tuple[datetime, float, float]] = []
    for row in rows:
        stamp = _aware(row.timestamp)
        if not replay and row.source_event_at is not None:
            stamp = _aware(row.source_event_at)
        notional = abs(row.notional_usd) or 0.0
        signed = math.copysign(notional, row.signed_size) if row.signed_size else 0.0
        out.append((stamp, signed, notional))
    return out


def _build_bars(
    session: Session, market: Market, spec: StrategySpec, replay: bool
) -> tuple[list[Bar], dict]:
    timeframe = next(
        (r.timeframe for r in spec.data_requirements if r.timeframe is not None), Timeframe.h1
    )
    seconds = _TIMEFRAME_SECONDS[timeframe]

    snapshots = session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market.id)
        .order_by(MarketSnapshot.timestamp.asc())
    ).all()
    if not snapshots:
        return [], {"snapshots": 0, "bars": 0}
    resampled = _resample(snapshots, seconds)

    needs_wallets = any(
        r.source in {DataSource.wallet_positions, DataSource.wallet_fills, DataSource.wallet_scores}
        for r in spec.data_requirements
    )
    exposure = (
        _wallet_exposure_series(session, market.base_asset or market.symbol, replay)
        if needs_wallets
        else []
    )

    bars: list[Bar] = []
    filled = {"close": 0, "funding": 0, "open_interest": 0, "wallets": 0}
    cursor = 0
    running_signed = 0.0
    running_notional = 0.0
    for snap in resampled:
        stamp = _aware(snap.timestamp)
        # Advance the wallet series only to observations at or before this bar.
        while cursor < len(exposure) and exposure[cursor][0] <= stamp:
            running_signed += exposure[cursor][1]
            running_notional += exposure[cursor][2]
            cursor += 1
        net = (running_signed / running_notional) if running_notional else None

        close = snap.mark_price or snap.last_price
        if close is not None:
            filled["close"] += 1
        if snap.funding_rate is not None:
            filled["funding"] += 1
        if snap.open_interest is not None:
            filled["open_interest"] += 1
        if net is not None:
            filled["wallets"] += 1

        bars.append(Bar(
            timestamp=stamp,
            close=close,
            funding_rate=snap.funding_rate,
            open_interest=snap.open_interest,
            wallet_net_exposure=net,
            wallet_consensus=net,
        ))

    total = len(bars) or 1
    coverage = {
        "snapshots": len(snapshots),
        "bars": len(bars),
        "timeframe": timeframe.value,
        "close_pct": round(filled["close"] / total, 4),
        "funding_pct": round(filled["funding"] / total, 4),
        "open_interest_pct": round(filled["open_interest"] / total, 4),
        "wallet_pct": round(filled["wallets"] / total, 4) if needs_wallets else None,
    }
    return bars, coverage


# ---- Simulation -------------------------------------------------------------


def _coverage_score(spec: StrategySpec, coverage: dict) -> float:
    """Fraction of the *required* families actually present on the bars."""
    needed = {r.source for r in spec.data_requirements if r.required}
    scores: list[float] = []
    if DataSource.market_price in needed:
        scores.append(coverage.get("close_pct", 0.0))
    if DataSource.funding in needed:
        scores.append(coverage.get("funding_pct", 0.0))
    if DataSource.open_interest in needed:
        scores.append(coverage.get("open_interest_pct", 0.0))
    if needed & {DataSource.wallet_positions, DataSource.wallet_fills, DataSource.wallet_scores}:
        scores.append(coverage.get("wallet_pct") or 0.0)
    return round(sum(scores) / len(scores), 4) if scores else 0.0


def align_markets(
    market_bars: dict[str, list[Bar]]
) -> tuple[list[datetime], dict[str, list[Bar]]]:
    """Put every market on one shared timeline.

    Indices must mean the same instant across markets, or a portfolio-level
    constraint (gross exposure, concurrent positions) would be comparing bars
    from different moments. Markets missing a bucket get an all-None bar, which
    evaluates as "unknown" and therefore never trades.
    """
    stamps = sorted({bar.timestamp for bars in market_bars.values() for bar in bars})
    aligned: dict[str, list[Bar]] = {}
    for symbol, bars in market_bars.items():
        by_stamp = {bar.timestamp: bar for bar in bars}
        aligned[symbol] = [by_stamp.get(stamp) or Bar(timestamp=stamp) for stamp in stamps]
    return stamps, aligned


def simulate(
    compiled: CompiledStrategy,
    bars: Sequence[Bar],
    *,
    starting_equity: float = 10_000.0,
    test_type: str = "historical",
) -> TestResult:
    """Single-market convenience wrapper over the portfolio simulator."""
    symbol = compiled.spec.universe.symbols[0] if compiled.spec.universe.symbols else ""
    return simulate_portfolio(
        compiled, {symbol: list(bars)}, starting_equity=starting_equity, test_type=test_type
    )


def simulate_portfolio(
    compiled: CompiledStrategy,
    market_bars: dict[str, list[Bar]],
    *,
    starting_equity: float = 10_000.0,
    test_type: str = "historical",
) -> TestResult:
    """Walk every market in the universe against one shared account.

    Equity, exposure and the position count are portfolio-wide, so the
    constraints in `spec.portfolio` bind the way they would live — a route that
    would open five positions at once is held to its own limit rather than
    quietly running five independent single-market backtests and summing them.
    """
    spec = compiled.spec
    market_bars = {s: b for s, b in market_bars.items() if b}
    if not market_bars:
        result = TestResult(test_type=test_type, bars=0)
        result.failure_cases.append("no market data available for this route's universe")
        return result

    stamps, aligned = align_markets(market_bars)
    result = TestResult(test_type=test_type, bars=len(stamps))
    if len(stamps) < compiled.warmup_bars + 2:
        result.failure_cases.append(
            f"only {len(stamps)} bars available; this route needs at least "
            f"{compiled.warmup_bars + 2} to produce a single decision"
        )
        return result

    series = {symbol: compiled.indicator_series(bars) for symbol, bars in aligned.items()}
    equity = starting_equity
    peak = equity
    max_drawdown = 0.0
    open_trades: dict[str, Trade] = {}
    open_index: dict[str, int] = {}
    cooldown_until: dict[str, datetime] = {}
    curve: list[dict] = []
    returns: list[float] = []

    fee_rate = spec.execution.taker_fee_bps / 10_000
    slip_rate = spec.execution.slippage_bps / 10_000
    allow_long = spec.portfolio.direction in {Direction.long_only, Direction.long_short}
    allow_short = spec.portfolio.direction in {Direction.short_only, Direction.long_short}
    bar_seconds = max(1, int((stamps[1] - stamps[0]).total_seconds()))

    def close_trade(symbol: str, trade: Trade, stamp: datetime, price: float, reason: str) -> None:
        nonlocal equity
        direction = 1.0 if trade.side == "long" else -1.0
        units = trade.size_usd / trade.entry_price
        gross = (price - trade.entry_price) * units * direction
        trade.exit_at = stamp
        trade.exit_price = price
        trade.fees_usd += trade.size_usd * fee_rate
        trade.slippage_usd += trade.size_usd * slip_rate
        trade.gross_pnl_usd = gross
        trade.net_pnl_usd = gross - trade.fees_usd - trade.slippage_usd - trade.funding_usd
        trade.exit_reason = reason
        equity += trade.net_pnl_usd
        result.trades.append(trade)

    # Stop one short of the end: a decision on the final bar has no next bar to
    # fill against, and filling it on its own bar is exactly the lookahead this
    # module exists to prevent.
    for i in range(compiled.warmup_bars, len(stamps) - 1):
        stamp = stamps[i]

        # Exits first, so capacity freed this bar is available to entries in the
        # same bar — otherwise a full book could never rotate.
        for symbol in list(open_trades):
            bars = aligned[symbol]
            bar, fill_bar = bars[i], bars[i + 1]
            if bar.close is None or fill_bar.close is None:
                continue
            trade = open_trades[symbol]

            if spec.execution.apply_funding and bar.funding_rate is not None:
                periods = bar_seconds / 28_800  # funding_rate is quoted per 8h
                direction = 1.0 if trade.side == "long" else -1.0
                trade.funding_usd += trade.size_usd * bar.funding_rate * periods * direction

            evaluation = compiled.evaluate(bars, i, series[symbol])
            move = (bar.close - trade.entry_price) / trade.entry_price * (
                1.0 if trade.side == "long" else -1.0
            )
            reason = ""
            if spec.stops.stop_loss_pct is not None and move <= -spec.stops.stop_loss_pct:
                reason = "stop_loss"
            elif spec.stops.take_profit_pct is not None and move >= spec.stops.take_profit_pct:
                reason = "take_profit"
            elif (
                spec.stops.max_holding_periods is not None
                and (i - open_index.get(symbol, i)) >= spec.stops.max_holding_periods
            ):
                reason = "time_limit"
            elif evaluation.exit:
                reason = "signal_reversal"
            if reason:
                close_trade(symbol, trade, fill_bar.timestamp, fill_bar.close, reason)
                if spec.portfolio.cooldown_seconds:
                    cooldown_until[symbol] = stamp + timedelta(
                        seconds=spec.portfolio.cooldown_seconds
                    )
                open_trades.pop(symbol, None)
                open_index.pop(symbol, None)

        # Entries, in a stable symbol order so the simulation is deterministic
        # when several markets signal on the same bar and capacity is scarce.
        for symbol in sorted(aligned):
            if symbol in open_trades:
                continue
            if len(open_trades) >= spec.portfolio.max_concurrent_positions:
                break
            bars = aligned[symbol]
            bar, fill_bar = bars[i], bars[i + 1]
            if bar.close is None or fill_bar.close is None:
                continue
            if symbol in cooldown_until and stamp < cooldown_until[symbol]:
                continue

            evaluation: Evaluation = compiled.evaluate(bars, i, series[symbol])
            if not evaluation.should_enter:
                continue

            # Long unless the strategy is short-only. Direction is not inferred
            # from a boolean entry signal: a spec that wants shorts says so via
            # portfolio.direction.
            side = "long" if allow_long else ("short" if allow_short else "")
            if not side:
                continue

            size = equity * spec.sizing.fraction * spec.sizing.max_leverage
            size = min(size, equity * spec.portfolio.max_position_per_market * spec.sizing.max_leverage)
            gross_open = sum(t.size_usd for t in open_trades.values())
            headroom = equity * spec.portfolio.max_gross_exposure - gross_open
            if headroom <= 0:
                continue
            size = min(size, headroom)
            if size <= 0:
                continue

            open_trades[symbol] = Trade(
                symbol=symbol,
                side=side,
                entry_at=fill_bar.timestamp,
                entry_price=fill_bar.close,
                size_usd=size,
                fees_usd=size * fee_rate,
                slippage_usd=size * slip_rate,
                entry_rules=tuple(name for name, held in evaluation.detail if held),
            )
            open_index[symbol] = i + 1

        peak = max(peak, equity)
        drawdown = (peak - equity) / peak if peak > 0 else 0.0
        max_drawdown = max(max_drawdown, drawdown)
        curve.append({"t": stamp.isoformat(), "equity": round(equity, 2)})
        if len(curve) > 1:
            prev = curve[-2]["equity"]
            if prev:
                returns.append((equity - prev) / prev)

    for symbol, trade in list(open_trades.items()):
        last = next((b for b in reversed(aligned[symbol]) if b.close is not None), None)
        if last is not None:
            close_trade(symbol, trade, last.timestamp, last.close, "end_of_test")

    result.period_start = stamps[0]
    result.period_end = stamps[-1]
    result.trade_count = len(result.trades)
    result.fees_usd = sum(t.fees_usd for t in result.trades)
    result.funding_usd = sum(t.funding_usd for t in result.trades)
    result.slippage_usd = sum(t.slippage_usd for t in result.trades)
    gross = sum(t.gross_pnl_usd for t in result.trades)
    net = sum(t.net_pnl_usd for t in result.trades)
    result.gross_return_pct = gross / starting_equity
    result.net_return_pct = net / starting_equity
    result.max_drawdown_pct = max_drawdown
    result.equity_curve = curve[-1000:]
    if result.trades:
        wins = sum(1 for t in result.trades if t.net_pnl_usd > 0)
        result.win_rate = wins / len(result.trades)

    if len(returns) > 2:
        mean = sum(returns) / len(returns)
        variance = sum((r - mean) ** 2 for r in returns) / len(returns)
        sd = math.sqrt(variance)
        periods_per_year = (365 * 86400) / bar_seconds
        result.risk_adjusted_return = (
            (mean / sd) * math.sqrt(periods_per_year) if sd > 0 else 0.0
        )

    result.cost_model = (
        f"taker {spec.execution.taker_fee_bps}bps + slippage "
        f"{spec.execution.slippage_bps}bps"
        + (" + funding" if spec.execution.apply_funding else " (funding excluded)")
    )
    return result


def _confidence(result: TestResult, coverage_score: float) -> float:
    """How much this *test* can be trusted — not how likely it is to profit.

    Driven by sample size and data completeness only. A route with four trades
    on 40% coverage should never present as a confident result, whatever its
    return happened to be.
    """
    trade_component = min(1.0, result.trade_count / 30.0)
    bar_component = min(1.0, result.bars / 500.0)
    return round(0.5 * trade_component + 0.3 * bar_component + 0.2 * coverage_score, 4)


def _failure_cases(result: TestResult, spec: StrategySpec, coverage_score: float) -> list[str]:
    cases = list(result.failure_cases)
    if result.trade_count == 0:
        cases.append("The route produced no trades over this period — its entry conditions never all held at once.")
    elif result.trade_count < 10:
        cases.append(
            f"Only {result.trade_count} trade{'s' if result.trade_count != 1 else ''}. "
            "That is too small a sample to distinguish skill from luck."
        )
    if coverage_score < 0.8:
        cases.append(
            f"Required data was present on {coverage_score:.0%} of bars; the rest were skipped."
        )
    if result.max_drawdown_pct > spec.portfolio.max_drawdown_pct:
        cases.append(
            f"Peak drawdown {result.max_drawdown_pct:.1%} exceeded the "
            f"{spec.portfolio.max_drawdown_pct:.0%} limit — live, the agent would have halted here."
        )
    costs = result.fees_usd + result.slippage_usd + abs(result.funding_usd)
    if result.gross_return_pct > 0 and result.net_return_pct <= 0:
        cases.append(
            f"Profitable before costs and unprofitable after: ${costs:,.0f} in fees, slippage and funding."
        )
    worst = min((t.net_pnl_usd for t in result.trades), default=0.0)
    if worst < 0:
        cases.append(f"Worst single trade lost ${abs(worst):,.0f}.")
    return cases


# ---- Persistence ------------------------------------------------------------


def run_test(
    session: Session,
    agent: StrategyAgent,
    version: AgentRouteVersion,
    *,
    test_type: str = "historical",
) -> RouteTest:
    """Run and persist one test of a route version."""
    if test_type not in {"historical", "replay"}:
        raise ValueError("test_type must be 'historical' or 'replay'")

    record = RouteTest(
        agent_id=agent.id, route_version_id=version.id, test_type=test_type,
        status="running", started_at=utcnow(),
    )
    session.add(record)
    session.flush()

    try:
        spec = StrategySpec.model_validate(json.loads(version.spec_json))
        compiled = compile_spec(spec)
        markets = _resolve_markets(session, spec)
        if not markets:
            raise ValueError(
                "no collected market matches this route's universe on the selected venue"
            )
        market_bars: dict[str, list[Bar]] = {}
        coverages: list[dict] = []
        for symbol, market in markets.items():
            bars, coverage = _build_bars(session, market, spec, replay=(test_type == "replay"))
            if bars:
                market_bars[symbol] = bars
                coverages.append(coverage)
        result = simulate_portfolio(compiled, market_bars, test_type=test_type)
        # Coverage is the weakest market's, not the average: a portfolio is only
        # as testable as its thinnest leg, and averaging would hide a market with
        # almost no data behind one that is well covered.
        score = min((_coverage_score(spec, c) for c in coverages), default=0.0)
        result.data_coverage = score
        result.test_confidence = _confidence(result, score)
        result.failure_cases = _failure_cases(result, spec, score)

        record.status = "complete"
        record.period_start = result.period_start
        record.period_end = result.period_end
        record.net_return_pct = result.net_return_pct
        record.gross_return_pct = result.gross_return_pct
        record.max_drawdown_pct = result.max_drawdown_pct
        record.risk_adjusted_return = result.risk_adjusted_return
        record.trade_count = result.trade_count
        record.win_rate = result.win_rate
        record.fees_usd = result.fees_usd
        record.funding_usd = result.funding_usd
        record.slippage_usd = result.slippage_usd
        record.data_coverage = result.data_coverage
        record.test_confidence = result.test_confidence
        record.failure_cases_json = json.dumps(result.failure_cases)
        record.equity_curve_json = json.dumps(result.equity_curve)
        record.trades_json = json.dumps([t.as_dict() for t in result.trades[:200]])
        record.cost_model = result.cost_model
    except Exception as exc:  # noqa: BLE001
        # A failed test is a recorded outcome, not a lost one — the user needs to
        # see why it could not run.
        record.status = "failed"
        record.error = f"{type(exc).__name__}: {exc}"[:500]

    record.finished_at = utcnow()
    session.add(record)
    if agent.status == "routing":
        agent.status = "testing"
        agent.updated_at = utcnow()
        session.add(agent)
    return record


def _resolve_markets(session: Session, spec: StrategySpec) -> dict[str, Market]:
    """Every symbol in the universe that this deployment actually collects.

    Capped by `universe.max_markets` so a route cannot quietly expand into a
    hundred-market book during a test that the live constraints would refuse.
    """
    venue_slugs = [v.value for v in spec.execution.venues]
    venue_ids = [
        v.id for v in session.exec(select(VenueModel).where(VenueModel.slug.in_(venue_slugs))).all()
    ]
    if not venue_ids:
        return {}
    markets = session.exec(
        select(Market).where(Market.venue_id.in_(venue_ids), Market.is_active == True)  # noqa: E712
    ).all()
    excluded = {s.upper() for s in spec.universe.exclude_symbols}
    resolved: dict[str, Market] = {}
    for symbol in (s.upper() for s in spec.universe.symbols):
        if symbol in excluded or symbol in resolved:
            continue
        for market in markets:
            if (market.base_asset or "").upper() == symbol or market.symbol.upper() == symbol:
                resolved[symbol] = market
                break
        if len(resolved) >= spec.universe.max_markets:
            break
    return resolved
