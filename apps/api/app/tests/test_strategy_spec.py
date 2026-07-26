"""The DSL must reject what the runtime cannot do.

These tests exist because the failure they prevent is silent: a spec naming an
indicator that does not exist, or asking for a comparator with no evaluator,
would otherwise compile, look reasonable in the Route Lab, and then simply never
fire — presenting as a strategy that found no opportunities.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.strategy_spec import (
    Comparator, Condition, ConditionGroup, DataRequirement, DataSource, Direction, Indicator,
    IndicatorKind, LogicOp, NoTradeRule, Operand, PortfolioConstraints, PositionSizing,
    SizingMethod, StrategySpec, Timeframe, Universe,
)


def build(**overrides) -> StrategySpec:
    base = dict(
        thesis="a testable thesis",
        universe=Universe(symbols=["eth"]),
        data_requirements=[DataRequirement(source=DataSource.market_price, timeframe=Timeframe.h1)],
        indicators=[
            Indicator(name="ma20", kind=IndicatorKind.sma, source=DataSource.market_price, period=20)
        ],
        entry=ConditionGroup(conditions=[
            Condition(
                left=Operand(indicator="ma20"), comparator=Comparator.gt, right=Operand(constant=1.0)
            )
        ]),
    )
    base.update(overrides)
    return StrategySpec(**base)


def test_valid_spec_normalizes_symbols():
    assert build().universe.symbols == ["ETH"]


def test_unknown_field_is_rejected():
    # A hallucinated sibling field must fail rather than being silently dropped,
    # which would leave half the intent unimplemented and unreported.
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        StrategySpec.model_validate(build().model_dump() | {"stop_loss_pct": 0.1})


def test_undeclared_indicator_is_rejected():
    payload = build().model_dump(mode="json")
    payload["entry"]["conditions"][0]["left"] = {"indicator": "ghost", "constant": None, "field_ref": None}
    with pytest.raises(ValidationError, match="undeclared indicators referenced"):
        StrategySpec.model_validate(payload)


def test_indicator_without_its_data_source_is_rejected():
    with pytest.raises(ValidationError, match="data sources not in data_requirements"):
        build(indicators=[
            Indicator(name="fund", kind=IndicatorKind.funding_rate, source=DataSource.funding)
        ], entry=ConditionGroup(conditions=[
            Condition(left=Operand(indicator="fund"), comparator=Comparator.gt, right=Operand(constant=0.0))
        ]))


def test_duplicate_indicator_names_are_rejected():
    indicator = Indicator(name="ma20", kind=IndicatorKind.sma, source=DataSource.market_price)
    with pytest.raises(ValidationError, match="indicator names must be unique"):
        build(indicators=[indicator, indicator])


def test_operand_must_set_exactly_one_source():
    with pytest.raises(ValidationError, match="exactly one"):
        Operand(indicator="x", constant=1.0)
    with pytest.raises(ValidationError, match="exactly one"):
        Operand()


def test_between_requires_an_upper_bound():
    with pytest.raises(ValidationError, match="requires right_upper"):
        Condition(
            left=Operand(constant=1.0), comparator=Comparator.between, right=Operand(constant=2.0)
        )


def test_right_upper_only_valid_with_between():
    with pytest.raises(ValidationError, match="only valid with comparator 'between'"):
        Condition(
            left=Operand(constant=1.0), comparator=Comparator.gt,
            right=Operand(constant=2.0), right_upper=Operand(constant=3.0),
        )


def test_unsupported_indicator_kind_is_rejected():
    with pytest.raises(ValidationError):
        Indicator(name="x", kind="neural_net")


def test_sizing_cannot_exceed_the_portfolio_cap():
    with pytest.raises(ValidationError, match="exceeds"):
        build(
            sizing=PositionSizing(fraction=0.9),
            portfolio=PortfolioConstraints(max_position_per_market=0.25),
        )


def test_leverage_cannot_exceed_gross_exposure():
    with pytest.raises(ValidationError, match="exceeds portfolio.max_gross_exposure"):
        build(
            sizing=PositionSizing(fraction=0.1, max_leverage=5.0),
            portfolio=PortfolioConstraints(max_position_per_market=0.25, max_gross_exposure=2.0),
        )


def test_sizing_method_requires_its_parameter():
    with pytest.raises(ValidationError, match="requires notional_usd"):
        PositionSizing(method=SizingMethod.fixed_notional)
    with pytest.raises(ValidationError, match="requires target_volatility_annual"):
        PositionSizing(method=SizingMethod.volatility_target)


def test_empty_condition_group_is_rejected():
    with pytest.raises(ValidationError, match="at least one condition"):
        ConditionGroup(conditions=[], groups=[])


def test_nesting_is_limited_to_two_levels():
    inner = ConditionGroup(conditions=[
        Condition(left=Operand(indicator="ma20"), comparator=Comparator.gt, right=Operand(constant=1.0))
    ])
    middle = ConditionGroup(op=LogicOp.any_of, groups=[inner])
    deep = ConditionGroup(op=LogicOp.all_of, groups=[middle])
    with pytest.raises(ValidationError, match="two levels"):
        build(entry=deep)


def test_no_trade_rule_indicators_are_also_checked():
    payload = build(no_trade_rules=[NoTradeRule(
        reason="skip after a large move",
        condition=ConditionGroup(conditions=[
            Condition(left=Operand(indicator="ma20"), comparator=Comparator.gt, right=Operand(constant=1.0))
        ]),
    )]).model_dump(mode="json")
    payload["no_trade_rules"][0]["condition"]["conditions"][0]["left"] = {
        "indicator": "missing", "constant": None, "field_ref": None
    }
    with pytest.raises(ValidationError, match="undeclared indicators referenced"):
        StrategySpec.model_validate(payload)


def test_direction_enum_is_closed():
    assert build(portfolio=PortfolioConstraints(direction=Direction.long_only)).portfolio.direction
    with pytest.raises(ValidationError):
        PortfolioConstraints(direction="sideways")
