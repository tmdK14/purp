"""Determinism, lookahead, and cost correctness in the simulator.

The lookahead test is the one that matters most: without it, every result this
system produces would be quietly optimistic, and no amount of UI labelling would
make the numbers honest.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.schemas.strategy_spec import (
    Comparator, Condition, ConditionGroup, DataRequirement, DataSource, Direction,
    ExecutionConstraints, Indicator, IndicatorKind, Operand, PortfolioConstraints,
    PositionSizing, StopRules, StrategySpec, Timeframe, Universe,
)
from app.services.strategy_compiler import Bar, compile_spec, spec_hash
from app.services.route_testing import simulate

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

FREE = ExecutionConstraints(taker_fee_bps=0.0, slippage_bps=0.0, apply_funding=False)


def crossover_spec(execution: ExecutionConstraints = FREE, **overrides) -> StrategySpec:
    base = dict(
        thesis="hold while price is above its moving average",
        universe=Universe(symbols=["ETH"]),
        data_requirements=[DataRequirement(source=DataSource.market_price, timeframe=Timeframe.h1)],
        indicators=[
            Indicator(name="ma3", kind=IndicatorKind.sma, source=DataSource.market_price, period=3)
        ],
        entry=ConditionGroup(conditions=[Condition(
            left=Operand(field_ref=DataSource.market_price),
            comparator=Comparator.gt, right=Operand(indicator="ma3"),
        )]),
        exit=ConditionGroup(conditions=[Condition(
            left=Operand(field_ref=DataSource.market_price),
            comparator=Comparator.lt, right=Operand(indicator="ma3"),
        )]),
        execution=execution,
        portfolio=PortfolioConstraints(direction=Direction.long_only, max_position_per_market=1.0),
        sizing=PositionSizing(fraction=1.0, max_leverage=1.0),
    )
    base.update(overrides)
    return StrategySpec(**base)


def bars_from(prices: list[float], funding: float | None = None) -> list[Bar]:
    return [
        Bar(timestamp=T0 + timedelta(hours=i), close=float(p), funding_rate=funding)
        for i, p in enumerate(prices)
    ]


# The signal fires at index 3 (110 > ma3 of 100). Index 4 is 120.
PRICES = [100, 100, 100, 110, 120, 130, 90, 80, 80, 80]


def test_fill_happens_on_the_bar_after_the_signal():
    """The core lookahead guard.

    Filling at the signal bar's own close would mean trading at a price that was
    only knowable once the bar had already ended.
    """
    result = simulate(compile_spec(crossover_spec()), bars_from(PRICES))
    assert result.trade_count == 1
    trade = result.trades[0]
    assert trade.entry_price == 120.0, "entry filled at the signal bar — lookahead bias"
    assert trade.entry_at == T0 + timedelta(hours=4)


def test_no_trade_is_opened_on_the_final_bar():
    # A decision on the last bar has no next bar to fill against; opening one
    # there would have to reuse the signal bar's price.
    rising = bars_from([100, 100, 100, 110, 120, 130, 140])
    result = simulate(compile_spec(crossover_spec()), rising)
    for trade in result.trades:
        assert trade.entry_at < rising[-1].timestamp


def test_simulation_is_deterministic():
    compiled = compile_spec(crossover_spec())
    first = simulate(compiled, bars_from(PRICES))
    second = simulate(compiled, bars_from(PRICES))
    assert first.net_return_pct == second.net_return_pct
    assert [t.as_dict() for t in first.trades] == [t.as_dict() for t in second.trades]


def test_costs_reduce_the_net_return():
    costly = crossover_spec(
        ExecutionConstraints(taker_fee_bps=10.0, slippage_bps=10.0, apply_funding=False)
    )
    result = simulate(compile_spec(costly), bars_from(PRICES))
    assert result.fees_usd > 0
    assert result.slippage_usd > 0
    assert result.net_return_pct < result.gross_return_pct


def test_funding_is_charged_to_a_held_long():
    with_funding = crossover_spec(
        ExecutionConstraints(taker_fee_bps=0.0, slippage_bps=0.0, apply_funding=True)
    )
    result = simulate(compile_spec(with_funding), bars_from(PRICES, funding=0.001))
    assert result.funding_usd > 0, "a long paying positive funding should be charged"
    assert result.net_return_pct < result.gross_return_pct


def test_funding_can_be_excluded():
    result = simulate(compile_spec(crossover_spec()), bars_from(PRICES, funding=0.001))
    assert result.funding_usd == 0.0
    assert "funding excluded" in result.cost_model


def test_stop_loss_closes_the_position():
    spec = crossover_spec(stops=StopRules(stop_loss_pct=0.05))
    # Enter at 120, then fall hard.
    result = simulate(compile_spec(spec), bars_from([100, 100, 100, 110, 120, 100, 95, 90, 85, 80]))
    assert result.trades
    assert result.trades[0].exit_reason == "stop_loss"


def test_take_profit_closes_the_position():
    spec = crossover_spec(stops=StopRules(take_profit_pct=0.10))
    result = simulate(compile_spec(spec), bars_from([100, 100, 100, 110, 120, 140, 160, 180, 200, 220]))
    assert result.trades
    assert result.trades[0].exit_reason == "take_profit"


def test_insufficient_history_produces_no_trades_and_says_why():
    result = simulate(compile_spec(crossover_spec()), bars_from([100, 101, 102]))
    assert result.trade_count == 0
    assert any("bars available" in case for case in result.failure_cases)


def test_confidence_stays_low_on_a_tiny_sample():
    result = simulate(compile_spec(crossover_spec()), bars_from(PRICES))
    assert result.test_confidence == 0.0  # not yet scored; run_test assigns it
    from app.services.route_testing import _confidence

    assert _confidence(result, coverage_score=1.0) < 0.5, "4 trades must not read as confident"


def test_spec_hash_is_stable_and_change_sensitive():
    spec = crossover_spec()
    assert spec_hash(spec) == spec_hash(StrategySpec.model_validate(spec.model_dump()))
    changed = crossover_spec(stops=StopRules(stop_loss_pct=0.07))
    assert spec_hash(changed) != spec_hash(spec)


def test_indicator_values_never_read_the_future():
    """An SMA at bar i must equal the SMA computed from bars 0..i alone."""
    compiled = compile_spec(crossover_spec())
    bars = bars_from(PRICES)
    full = compiled.indicator_series(bars)["ma3"]
    for i in range(len(bars)):
        truncated = compiled.indicator_series(bars[: i + 1])["ma3"]
        assert truncated[i] == full[i], f"indicator at bar {i} changed when future bars were removed"
