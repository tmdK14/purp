"""Compile a StrategySpec into deterministic, evaluable rules.

This module is the boundary between the part of the system a language model
influences and the part that decides. The model writes a spec; everything below
is ordinary arithmetic with no model in the loop. Indicator values, condition
outcomes and the resulting signal are reproducible from the same bars forever,
which is what makes a decision record auditable and a backtest meaningful.

Bars, not ticks. A `Bar` is one aligned observation across every data family the
spec asked for; the compiler never looks past index `i` when evaluating bar `i`.
That single rule is the lookahead guard, and `route_testing` depends on it.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional, Sequence

from ..schemas.strategy_spec import (
    Comparator, Condition, ConditionGroup, DataSource, Indicator, IndicatorKind, LogicOp,
    Operand, StrategySpec,
)

COMPILER_VERSION = "strategy-compiler-v1"

# Bar fields each DataSource contributes. Referenced by field_ref operands and by
# the indicator evaluators.
_SOURCE_FIELD: dict[DataSource, str] = {
    DataSource.market_price: "close",
    DataSource.funding: "funding_rate",
    DataSource.open_interest: "open_interest",
    DataSource.orderbook: "spread_bps",
    DataSource.trade_flow: "volume_delta",
    DataSource.wallet_positions: "wallet_net_exposure",
    DataSource.wallet_fills: "wallet_flow",
    DataSource.wallet_scores: "wallet_consensus",
    DataSource.news: "news_sentiment",
    DataSource.document: "document_signal",
}


@dataclass(frozen=True)
class Bar:
    """One aligned observation. Missing families are None, never zero.

    Zero is a real value for funding and flow; conflating "no data" with "no
    funding" would let a strategy trade confidently on absence.
    """

    timestamp: datetime
    close: Optional[float] = None
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    spread_bps: Optional[float] = None
    volume_delta: Optional[float] = None
    wallet_net_exposure: Optional[float] = None
    wallet_flow: Optional[float] = None
    wallet_consensus: Optional[float] = None
    news_sentiment: Optional[float] = None
    document_signal: Optional[float] = None

    def get(self, name: str) -> Optional[float]:
        return getattr(self, name, None)


@dataclass
class CompiledStrategy:
    spec: StrategySpec
    spec_hash: str
    compiler_version: str
    required_sources: tuple[DataSource, ...]
    # Longest lookback any indicator needs; bars before this cannot be evaluated.
    warmup_bars: int
    notes: tuple[str, ...] = ()
    _indicators: dict[str, Indicator] = field(default_factory=dict)

    def indicator_series(self, bars: Sequence[Bar]) -> dict[str, list[Optional[float]]]:
        return {name: _compute(ind, bars) for name, ind in self._indicators.items()}

    def evaluate(
        self, bars: Sequence[Bar], index: int, series: dict[str, list[Optional[float]]]
    ) -> "Evaluation":
        return _evaluate_at(self, bars, index, series)


@dataclass(frozen=True)
class Evaluation:
    """The outcome of one bar, with enough detail to explain itself."""

    index: int
    timestamp: datetime
    entry: bool
    confirmation: bool
    exit: bool
    blocked_by: tuple[str, ...]  # no-trade rule reasons that fired
    # Per-condition outcomes, for the decision record.
    detail: tuple[tuple[str, bool], ...]

    @property
    def should_enter(self) -> bool:
        return self.entry and self.confirmation and not self.blocked_by


# ---- Hashing ----------------------------------------------------------------


def canonical_json(spec: StrategySpec) -> str:
    """Byte-stable serialization. The hash of this is what a user approves."""
    return json.dumps(
        spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def spec_hash(spec: StrategySpec) -> str:
    return hashlib.sha256(canonical_json(spec).encode("utf-8")).hexdigest()


# ---- Indicators -------------------------------------------------------------
#
# Each returns a list aligned 1:1 with `bars`, holding None wherever there is not
# yet enough history. None propagates through conditions as "unknown", which
# evaluates false — a strategy never acts on a value it could not compute.


def _values(bars: Sequence[Bar], field_name: str) -> list[Optional[float]]:
    return [b.get(field_name) for b in bars]


def _window(values: Sequence[Optional[float]], i: int, period: int) -> Optional[list[float]]:
    if i + 1 < period:
        return None
    chunk = values[i + 1 - period : i + 1]
    if any(v is None for v in chunk):
        return None
    return [float(v) for v in chunk]  # type: ignore[arg-type]


def _sma(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = []
    for i in range(len(values)):
        w = _window(values, i, period)
        out.append(sum(w) / period if w else None)
    return out


def _ema(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    alpha = 2.0 / (period + 1.0)
    out: list[Optional[float]] = []
    prev: Optional[float] = None
    for i, v in enumerate(values):
        if v is None:
            out.append(prev)
            continue
        # Seed on the first full window so the series does not start biased
        # toward whatever the earliest single observation happened to be.
        if prev is None:
            w = _window(values, i, period)
            prev = sum(w) / period if w else None
            out.append(prev)
            continue
        prev = alpha * float(v) + (1 - alpha) * prev
        out.append(prev)
    return out


def _rsi(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    for i in range(len(values)):
        w = _window(values, i, period + 1)
        if not w:
            continue
        gains = [max(0.0, w[j + 1] - w[j]) for j in range(len(w) - 1)]
        losses = [max(0.0, w[j] - w[j + 1]) for j in range(len(w) - 1)]
        avg_gain, avg_loss = sum(gains) / period, sum(losses) / period
        if avg_loss == 0:
            out[i] = 100.0 if avg_gain > 0 else 50.0
        else:
            out[i] = 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def _returns(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    for i in range(len(values)):
        if i < period:
            continue
        prev, cur = values[i - period], values[i]
        if prev in (None, 0) or cur is None:
            continue
        out[i] = (float(cur) - float(prev)) / abs(float(prev))
    return out


def _realized_vol(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    rets = _returns(values, 1)
    out: list[Optional[float]] = [None] * len(values)
    for i in range(len(values)):
        w = _window(rets, i, period)
        if not w:
            continue
        mean = sum(w) / period
        out[i] = math.sqrt(sum((r - mean) ** 2 for r in w) / period)
    return out


def _atr(bars: Sequence[Bar], period: int) -> list[Optional[float]]:
    # Without OHLC the honest proxy is mean absolute close-to-close change. Named
    # atr because that is what the user asked for; `route_validator` reports the
    # approximation rather than letting it pass as a true ATR.
    closes = _values(bars, "close")
    out: list[Optional[float]] = [None] * len(bars)
    for i in range(len(bars)):
        w = _window(closes, i, period + 1)
        if not w:
            continue
        out[i] = sum(abs(w[j + 1] - w[j]) for j in range(len(w) - 1)) / period
    return out


def _zscore(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    for i in range(len(values)):
        w = _window(values, i, period)
        if not w:
            continue
        mean = sum(w) / period
        sd = math.sqrt(sum((x - mean) ** 2 for x in w) / period)
        out[i] = 0.0 if sd == 0 else (w[-1] - mean) / sd
    return out


def _percentile_rank(values: Sequence[Optional[float]], period: int) -> list[Optional[float]]:
    out: list[Optional[float]] = [None] * len(values)
    for i in range(len(values)):
        w = _window(values, i, period)
        if not w:
            continue
        current = w[-1]
        out[i] = sum(1 for x in w if x <= current) / period
    return out


def _passthrough(values: Sequence[Optional[float]]) -> list[Optional[float]]:
    return list(values)


def _compute(indicator: Indicator, bars: Sequence[Bar]) -> list[Optional[float]]:
    field_name = _SOURCE_FIELD[indicator.source]
    values = _values(bars, field_name)
    kind, period = indicator.kind, indicator.period

    if kind is IndicatorKind.sma:
        return _sma(values, period)
    if kind is IndicatorKind.ema:
        return _ema(values, period)
    if kind is IndicatorKind.rsi:
        return _rsi(values, period)
    if kind is IndicatorKind.atr:
        return _atr(bars, period)
    if kind is IndicatorKind.realized_volatility:
        return _realized_vol(values, period)
    if kind is IndicatorKind.return_pct:
        return _returns(values, period)
    if kind is IndicatorKind.zscore:
        return _zscore(values, period)
    if kind is IndicatorKind.percentile_rank:
        return _percentile_rank(values, period)
    if kind is IndicatorKind.open_interest_change:
        return _returns(_values(bars, "open_interest"), period)
    # The remaining kinds read a bar field directly: the collectors already
    # aggregate wallet exposure/consensus and funding into the bar.
    if kind is IndicatorKind.wallet_net_exposure:
        return _passthrough(_values(bars, "wallet_net_exposure"))
    if kind is IndicatorKind.wallet_consensus:
        return _passthrough(_values(bars, "wallet_consensus"))
    if kind is IndicatorKind.funding_rate:
        return _passthrough(_values(bars, "funding_rate"))
    # Unreachable while the enum and this dispatch agree; raising keeps them
    # honest if a member is added without an evaluator.
    raise ValueError(f"no evaluator for indicator kind {kind!r}")


def _warmup_for(indicator: Indicator) -> int:
    if indicator.kind in {IndicatorKind.rsi, IndicatorKind.atr}:
        return indicator.period + 1
    if indicator.kind in {
        IndicatorKind.wallet_net_exposure,
        IndicatorKind.wallet_consensus,
        IndicatorKind.funding_rate,
    }:
        return 1
    return indicator.period


# ---- Condition evaluation ---------------------------------------------------


def _operand_value(
    operand: Operand, bars: Sequence[Bar], i: int, series: dict[str, list[Optional[float]]]
) -> Optional[float]:
    if operand.constant is not None:
        return operand.constant
    if operand.indicator is not None:
        values = series.get(operand.indicator)
        return values[i] if values and i < len(values) else None
    if operand.field_ref is not None:
        return bars[i].get(_SOURCE_FIELD[operand.field_ref])
    return None


_COMPARATORS: dict[Comparator, Callable[[float, float], bool]] = {
    Comparator.gt: lambda a, b: a > b,
    Comparator.gte: lambda a, b: a >= b,
    Comparator.lt: lambda a, b: a < b,
    Comparator.lte: lambda a, b: a <= b,
}


def _condition_holds(
    condition: Condition, bars: Sequence[Bar], i: int, series: dict[str, list[Optional[float]]]
) -> bool:
    left = _operand_value(condition.left, bars, i, series)
    right = _operand_value(condition.right, bars, i, series)
    if left is None or right is None:
        return False  # unknown is never true

    comparator = condition.comparator
    if comparator in _COMPARATORS:
        return _COMPARATORS[comparator](left, right)

    if comparator is Comparator.between:
        upper = _operand_value(condition.right_upper, bars, i, series) if condition.right_upper else None
        return upper is not None and right <= left <= upper

    # Crossings need the previous bar, so they are undefined at index 0. Treating
    # that as False (rather than comparing against nothing) keeps the first bar
    # from manufacturing a spurious signal at the start of every backtest.
    if i == 0:
        return False
    prev_left = _operand_value(condition.left, bars, i - 1, series)
    prev_right = _operand_value(condition.right, bars, i - 1, series)
    if prev_left is None or prev_right is None:
        return False
    if comparator is Comparator.crosses_above:
        return prev_left <= prev_right and left > right
    if comparator is Comparator.crosses_below:
        return prev_left >= prev_right and left < right
    raise ValueError(f"no evaluator for comparator {comparator!r}")


def _condition_with_persistence(
    condition: Condition, bars: Sequence[Bar], i: int, series: dict[str, list[Optional[float]]]
) -> bool:
    if condition.persistence <= 1:
        return _condition_holds(condition, bars, i, series)
    if i + 1 < condition.persistence:
        return False
    return all(
        _condition_holds(condition, bars, j, series)
        for j in range(i + 1 - condition.persistence, i + 1)
    )


def _group_holds(
    group: Optional[ConditionGroup],
    bars: Sequence[Bar],
    i: int,
    series: dict[str, list[Optional[float]]],
    detail: list[tuple[str, bool]],
    label: str,
) -> bool:
    if group is None:
        return True
    results = [_condition_with_persistence(c, bars, i, series) for c in group.conditions]
    for n, (condition, result) in enumerate(zip(group.conditions, results)):
        detail.append((f"{label}.{n}:{_describe(condition)}", result))
    results.extend(
        _group_holds(g, bars, i, series, detail, f"{label}.g{n}")
        for n, g in enumerate(group.groups)
    )
    if group.op is LogicOp.all_of:
        return all(results)
    if group.op is LogicOp.any_of:
        return any(results)
    return not any(results)  # none_of


def _describe_operand(operand: Operand) -> str:
    if operand.indicator:
        return operand.indicator
    if operand.field_ref:
        return operand.field_ref.value
    return f"{operand.constant:g}" if operand.constant is not None else "?"


def _describe(condition: Condition) -> str:
    text = (
        f"{_describe_operand(condition.left)} {condition.comparator.value} "
        f"{_describe_operand(condition.right)}"
    )
    if condition.right_upper:
        text += f"..{_describe_operand(condition.right_upper)}"
    return text


def _evaluate_at(
    compiled: CompiledStrategy,
    bars: Sequence[Bar],
    index: int,
    series: dict[str, list[Optional[float]]],
) -> Evaluation:
    spec = compiled.spec
    detail: list[tuple[str, bool]] = []
    entry = _group_holds(spec.entry, bars, index, series, detail, "entry")
    confirmation = _group_holds(spec.confirmation, bars, index, series, detail, "confirm")
    exit_signal = (
        _group_holds(spec.exit, bars, index, series, detail, "exit") if spec.exit else False
    )
    blocked = tuple(
        rule.reason
        for n, rule in enumerate(spec.no_trade_rules)
        if _group_holds(rule.condition, bars, index, series, detail, f"no_trade.{n}")
    )
    return Evaluation(
        index=index,
        timestamp=bars[index].timestamp,
        entry=entry,
        confirmation=confirmation,
        exit=exit_signal,
        blocked_by=blocked,
        detail=tuple(detail),
    )


# ---- Entry point ------------------------------------------------------------


def compile_spec(spec: StrategySpec) -> CompiledStrategy:
    """Turn a validated spec into an evaluable strategy.

    The spec is already structurally valid by the time it gets here — pydantic
    enforced that. This step resolves indicators, computes the warm-up budget,
    and produces the hash the rest of the system versions against.
    """
    indicators = {i.name: i for i in spec.indicators}
    warmup = max((_warmup_for(i) for i in spec.indicators), default=1)
    # A crossing needs one prior bar beyond whatever the indicators need.
    warmup = max(warmup, 2)

    notes: list[str] = []
    if any(i.kind is IndicatorKind.atr for i in spec.indicators):
        notes.append(
            "ATR is approximated from close-to-close movement; the collected "
            "snapshots carry no intra-bar high/low."
        )

    return CompiledStrategy(
        spec=spec,
        spec_hash=spec_hash(spec),
        compiler_version=COMPILER_VERSION,
        required_sources=tuple(dict.fromkeys(r.source for r in spec.data_requirements)),
        warmup_bars=warmup,
        notes=tuple(notes),
        _indicators=indicators,
    )
