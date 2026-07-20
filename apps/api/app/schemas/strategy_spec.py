"""The strategy DSL: a closed, typed description of what an agent may do.

A language model proposes one of these; a deterministic compiler turns it into
executable rules. The whole point of the constraint is that the model cannot
invent capability. Every operator, indicator, and data field below is an
enumerated member, so a spec asking for something the runtime cannot actually do
fails validation loudly instead of being silently approximated into a strategy
the user never described.

Design rules for anyone extending this:

* Add capability by adding an enum member AND the code that evaluates it. An
  enum member without an evaluator is a lie told to the user.
* Never add a free-form escape hatch (`expression: str`, `custom_code`, ...).
  That is arbitrary code execution wearing a schema, and it defeats validation,
  simulation, and the risk engine at once.
* Keep every field JSON-serializable and order-stable — the spec is hashed, and
  the hash is what a deployment approves.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SPEC_VERSION = "strategy-spec-v1"


class _Base(BaseModel):
    # Reject unknown keys rather than ignoring them. A model that hallucinates
    # `stop_loss_pct` next to the real `stop_loss` must fail, not have half its
    # intent silently dropped on the floor.
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- Enumerations: the full extent of what the runtime supports --------------


class Venue(str, Enum):
    hyperliquid = "hyperliquid"
    lighter = "lighter"


class Timeframe(str, Enum):
    m1 = "1m"
    m5 = "5m"
    m15 = "15m"
    h1 = "1h"
    h4 = "4h"
    d1 = "1d"


class DataSource(str, Enum):
    """Data families an agent may require. Each maps to a real collector."""

    market_price = "market_price"
    funding = "funding"
    open_interest = "open_interest"
    orderbook = "orderbook"
    trade_flow = "trade_flow"
    wallet_positions = "wallet_positions"
    wallet_fills = "wallet_fills"
    wallet_scores = "wallet_scores"
    news = "news"
    document = "document"


class IndicatorKind(str, Enum):
    sma = "sma"
    ema = "ema"
    rsi = "rsi"
    atr = "atr"
    realized_volatility = "realized_volatility"
    return_pct = "return_pct"
    zscore = "zscore"
    percentile_rank = "percentile_rank"
    # Purp-native aggregates over the tracked-wallet cohort.
    wallet_net_exposure = "wallet_net_exposure"
    wallet_consensus = "wallet_consensus"
    funding_rate = "funding_rate"
    open_interest_change = "open_interest_change"


class Comparator(str, Enum):
    gt = "gt"
    gte = "gte"
    lt = "lt"
    lte = "lte"
    crosses_above = "crosses_above"
    crosses_below = "crosses_below"
    between = "between"


class LogicOp(str, Enum):
    all_of = "all_of"
    any_of = "any_of"
    none_of = "none_of"


class SizingMethod(str, Enum):
    fixed_fraction = "fixed_fraction"
    fixed_notional = "fixed_notional"
    volatility_target = "volatility_target"
    signal_proportional = "signal_proportional"


class Direction(str, Enum):
    long_only = "long_only"
    short_only = "short_only"
    long_short = "long_short"


class ExitReason(str, Enum):
    stop_loss = "stop_loss"
    take_profit = "take_profit"
    trailing_stop = "trailing_stop"
    signal_reversal = "signal_reversal"
    time_limit = "time_limit"
    risk_limit = "risk_limit"


# ---- Universe and data ------------------------------------------------------


class Universe(_Base):
    """Which markets the agent may touch."""

    symbols: list[str] = Field(default_factory=list, max_length=50)
    # An empty symbol list means "whatever the venue lists", which is only safe
    # with a cap. Unbounded universes are how a focused idea becomes a 200-market
    # basis book nobody asked for.
    max_markets: int = Field(default=5, ge=1, le=50)
    asset_class: Literal["crypto", "pre_ipo"] = "crypto"
    exclude_symbols: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("symbols", "exclude_symbols")
    @classmethod
    def _normalize(cls, value: list[str]) -> list[str]:
        return [s.strip().upper() for s in value if s.strip()]


class DataRequirement(_Base):
    """A data family the strategy needs, and how stale it may be."""

    source: DataSource
    timeframe: Optional[Timeframe] = None
    lookback_periods: int = Field(default=100, ge=1, le=5000)
    # Past this age the datum is refused outright. Trading on data you cannot
    # date is the failure mode this field exists to prevent.
    max_age_seconds: int = Field(default=3600, ge=1, le=604_800)
    # False means the strategy can still evaluate without it, in degraded form.
    required: bool = True


class Indicator(_Base):
    """A named derived value the rules may reference."""

    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]*$")
    kind: IndicatorKind
    source: DataSource = DataSource.market_price
    timeframe: Optional[Timeframe] = None
    period: int = Field(default=14, ge=1, le=5000)
    # Second period for the kinds that need one (e.g. a zscore window).
    secondary_period: Optional[int] = Field(default=None, ge=1, le=5000)


# ---- Conditions -------------------------------------------------------------


class Operand(_Base):
    """One side of a comparison: an indicator, a constant, or a raw field."""

    indicator: Optional[str] = None
    constant: Optional[float] = None
    field_ref: Optional[DataSource] = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "Operand":
        provided = [x is not None for x in (self.indicator, self.constant, self.field_ref)]
        if sum(provided) != 1:
            raise ValueError("operand must set exactly one of indicator, constant, field_ref")
        return self


class Condition(_Base):
    left: Operand
    comparator: Comparator
    right: Operand
    # Only for `between`; the inclusive upper bound.
    right_upper: Optional[Operand] = None
    # The condition must hold for this many consecutive evaluations before it
    # counts. Debounces a threshold that a single noisy tick would otherwise trip.
    persistence: int = Field(default=1, ge=1, le=100)

    @model_validator(mode="after")
    def _between_needs_upper(self) -> "Condition":
        if self.comparator is Comparator.between and self.right_upper is None:
            raise ValueError("comparator 'between' requires right_upper")
        if self.comparator is not Comparator.between and self.right_upper is not None:
            raise ValueError("right_upper is only valid with comparator 'between'")
        return self


class ConditionGroup(_Base):
    """A boolean combination of conditions, one level of nesting permitted."""

    op: LogicOp = LogicOp.all_of
    conditions: list[Condition] = Field(default_factory=list, max_length=20)
    groups: list["ConditionGroup"] = Field(default_factory=list, max_length=5)
    # Bounded depth keeps evaluation cheap, explainable, and provably terminating.
    # Deeply nested logic is also unreviewable by the user, which defeats the point.

    @model_validator(mode="after")
    def _non_empty(self) -> "ConditionGroup":
        if not self.conditions and not self.groups:
            raise ValueError("condition group must contain at least one condition or group")
        return self

    def depth(self) -> int:
        return 1 + max((g.depth() for g in self.groups), default=0)


ConditionGroup.model_rebuild()


# ---- Sizing, risk, exits ----------------------------------------------------


class PositionSizing(_Base):
    method: SizingMethod = SizingMethod.fixed_fraction
    # Fraction of agent capital per position, for fixed_fraction /
    # signal_proportional. 0.02 == 2%.
    fraction: float = Field(default=0.02, gt=0.0, le=1.0)
    notional_usd: Optional[float] = Field(default=None, gt=0.0)
    target_volatility_annual: Optional[float] = Field(default=None, gt=0.0, le=10.0)
    max_leverage: float = Field(default=1.0, ge=1.0, le=20.0)

    @model_validator(mode="after")
    def _method_has_its_parameter(self) -> "PositionSizing":
        if self.method is SizingMethod.fixed_notional and self.notional_usd is None:
            raise ValueError("fixed_notional sizing requires notional_usd")
        if self.method is SizingMethod.volatility_target and self.target_volatility_annual is None:
            raise ValueError("volatility_target sizing requires target_volatility_annual")
        return self


class StopRules(_Base):
    stop_loss_pct: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    take_profit_pct: Optional[float] = Field(default=None, gt=0.0, le=10.0)
    trailing_stop_pct: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    max_holding_periods: Optional[int] = Field(default=None, ge=1, le=10_000)


class PortfolioConstraints(_Base):
    direction: Direction = Direction.long_short
    max_concurrent_positions: int = Field(default=3, ge=1, le=50)
    max_gross_exposure: float = Field(default=1.0, gt=0.0, le=10.0)
    max_position_per_market: float = Field(default=0.25, gt=0.0, le=1.0)
    # Hard shutdowns. The runtime owns these; no model output can raise them.
    max_daily_loss_pct: float = Field(default=0.05, gt=0.0, le=1.0)
    max_drawdown_pct: float = Field(default=0.20, gt=0.0, le=1.0)
    # Wait this long after closing a market before re-entering it, so a
    # oscillating signal cannot churn fees.
    cooldown_seconds: int = Field(default=0, ge=0, le=604_800)


class ExecutionConstraints(_Base):
    venues: list[Venue] = Field(default_factory=lambda: [Venue.hyperliquid], min_length=1)
    order_type: Literal["market", "limit"] = "market"
    max_slippage_bps: float = Field(default=25.0, gt=0.0, le=1000.0)
    # Refuse to trade a market too thin to absorb the intended size.
    min_liquidity_usd: float = Field(default=0.0, ge=0.0)
    # Assumed round-trip cost applied in simulation. Optimistic values here are
    # the most common way a backtest flatters itself.
    taker_fee_bps: float = Field(default=4.5, ge=0.0, le=100.0)
    slippage_bps: float = Field(default=5.0, ge=0.0, le=1000.0)
    apply_funding: bool = True


class FreshnessPolicy(_Base):
    """What to do when required data is late."""

    on_stale_data: Literal["skip", "close_positions", "halt"] = "skip"
    max_consecutive_stale_runs: int = Field(default=3, ge=1, le=100)


class EmergencyBehavior(_Base):
    on_risk_breach: Literal["halt", "close_positions", "close_and_halt"] = "close_and_halt"
    on_venue_error: Literal["retry", "skip", "halt"] = "retry"
    max_consecutive_errors: int = Field(default=5, ge=1, le=100)


class NoTradeRule(_Base):
    """A stated condition under which the strategy deliberately stands aside."""

    reason: str = Field(min_length=1, max_length=200)
    condition: ConditionGroup


# ---- The specification ------------------------------------------------------


class StrategySpec(_Base):
    """The complete, typed description of a candidate strategy."""

    spec_version: Literal["strategy-spec-v1"] = SPEC_VERSION
    thesis: str = Field(min_length=1, max_length=2000)
    universe: Universe
    data_requirements: list[DataRequirement] = Field(min_length=1, max_length=20)
    indicators: list[Indicator] = Field(default_factory=list, max_length=30)
    entry: ConditionGroup
    # Extra gates that must also pass before entry — kept separate from `entry`
    # so the UI and the decision record can say which one actually rejected a
    # trade ("the signal fired, the news filter vetoed it").
    confirmation: Optional[ConditionGroup] = None
    exit: Optional[ConditionGroup] = None
    no_trade_rules: list[NoTradeRule] = Field(default_factory=list, max_length=10)
    sizing: PositionSizing = Field(default_factory=PositionSizing)
    stops: StopRules = Field(default_factory=StopRules)
    portfolio: PortfolioConstraints = Field(default_factory=PortfolioConstraints)
    execution: ExecutionConstraints = Field(default_factory=ExecutionConstraints)
    freshness: FreshnessPolicy = Field(default_factory=FreshnessPolicy)
    emergency: EmergencyBehavior = Field(default_factory=EmergencyBehavior)
    evaluation_interval_seconds: int = Field(default=3600, ge=60, le=86_400)
    expected_trades_per_week: Optional[float] = Field(default=None, ge=0.0, le=1000.0)

    @model_validator(mode="after")
    def _references_resolve(self) -> "StrategySpec":
        """Every indicator referenced by a rule must be declared.

        Caught here rather than at evaluation time: a spec naming an indicator
        that does not exist would otherwise compile, pass review, and then
        silently never fire — the worst possible failure, because it looks like
        a strategy that simply found no opportunities.
        """
        declared = {i.name for i in self.indicators}
        if len(declared) != len(self.indicators):
            raise ValueError("indicator names must be unique")

        missing: set[str] = set()

        def walk(group: Optional[ConditionGroup]) -> None:
            if group is None:
                return
            for condition in group.conditions:
                for operand in (condition.left, condition.right, condition.right_upper):
                    if operand is not None and operand.indicator and operand.indicator not in declared:
                        missing.add(operand.indicator)
            for nested in group.groups:
                walk(nested)

        walk(self.entry)
        walk(self.confirmation)
        walk(self.exit)
        for rule in self.no_trade_rules:
            walk(rule.condition)
        if missing:
            raise ValueError(f"undeclared indicators referenced: {sorted(missing)}")

        # An indicator needs its data family requested, or it has nothing to read.
        requested = {r.source for r in self.data_requirements}
        unmet = {i.source for i in self.indicators} - requested
        if unmet:
            raise ValueError(
                f"indicators need data sources not in data_requirements: "
                f"{sorted(s.value for s in unmet)}"
            )

        if self.entry.depth() > 2 or (self.exit and self.exit.depth() > 2):
            raise ValueError("condition nesting is limited to two levels")

        # Sizing that cannot respect the portfolio cap is a contradiction, not a
        # preference — resolving it silently would mean overriding the user.
        if self.sizing.fraction > self.portfolio.max_position_per_market:
            raise ValueError(
                f"sizing.fraction ({self.sizing.fraction}) exceeds "
                f"portfolio.max_position_per_market ({self.portfolio.max_position_per_market})"
            )
        if self.sizing.max_leverage > 1.0 and self.portfolio.max_gross_exposure < self.sizing.max_leverage:
            raise ValueError("sizing.max_leverage exceeds portfolio.max_gross_exposure")
        return self


__all__ = [
    "SPEC_VERSION",
    "Comparator",
    "Condition",
    "ConditionGroup",
    "DataRequirement",
    "DataSource",
    "Direction",
    "EmergencyBehavior",
    "ExecutionConstraints",
    "ExitReason",
    "FreshnessPolicy",
    "Indicator",
    "IndicatorKind",
    "LogicOp",
    "NoTradeRule",
    "Operand",
    "PortfolioConstraints",
    "PositionSizing",
    "SizingMethod",
    "StopRules",
    "StrategySpec",
    "Timeframe",
    "Universe",
    "Venue",
]
