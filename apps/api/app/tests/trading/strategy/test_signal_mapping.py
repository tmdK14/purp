"""Tests for evaluation->ProposalDraft mapping (Plan 7, Phase 3B)."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from decimal import Decimal

from app.schemas.strategy_spec import StrategySpec
from app.services.strategy_compiler import Evaluation
from app.trading.strategy.signal_mapping import (
    map_evaluation_to_draft,
    resolve_side_order,
    signal_confidence,
)
from app.venues.lighter.types import MarketMeta

_TS = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)

_SPEC_DICT = {
    "spec_version": "strategy-spec-v1",
    "thesis": "buy when price positive",
    "universe": {"symbols": ["ETH"], "max_markets": 1},
    "data_requirements": [{"source": "market_price", "max_age_seconds": 3600}],
    "indicators": [],
    "entry": {
        "op": "all_of",
        "conditions": [
            {"left": {"field_ref": "market_price"}, "comparator": "gt",
             "right": {"constant": 0.0}}
        ],
    },
    "sizing": {"method": "fixed_notional", "notional_usd": 50.0},
    "stops": {"stop_loss_pct": 0.05, "take_profit_pct": 0.1},
    "portfolio": {"direction": "long_only"},
    "execution": {"venues": ["lighter"], "order_type": "limit"},
    "evaluation_interval_seconds": 3600,
}


def _spec(**over) -> StrategySpec:
    d = copy.deepcopy(_SPEC_DICT)
    for k, v in over.items():
        d[k] = v
    return StrategySpec.model_validate(d)


def _meta() -> MarketMeta:
    return MarketMeta(
        market_id=2, symbol="ETH", status="active", size_decimals=3,
        price_decimals=2, min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("1"), taker_fee=Decimal("0.0005"),
        maker_fee=Decimal("0.0002"),
    )


def _eval(detail=(("entry.0:market_price gt 0", True),)) -> Evaluation:
    return Evaluation(
        index=0, timestamp=_TS, entry=True, confirmation=True, exit=False,
        blocked_by=(), detail=tuple(detail),
    )


# ---- signal_confidence ------------------------------------------------------


def test_signal_confidence_empty_detail_is_one():
    ev = Evaluation(index=0, timestamp=_TS, entry=True, confirmation=True,
                    exit=False, blocked_by=(), detail=())
    assert signal_confidence(ev) == Decimal(1)


def test_signal_confidence_fraction_of_passed():
    ev = _eval(detail=(("a", True), ("b", False)))
    assert signal_confidence(ev) == Decimal("0.5000")


def test_signal_confidence_in_unit_interval():
    ev = _eval(detail=(("a", True), ("b", True), ("c", False)))
    c = signal_confidence(ev)
    assert Decimal(0) <= c <= Decimal(1)


# ---- resolve_side_order -----------------------------------------------------


def test_resolve_side_order_long_only_buy_limit():
    side, ot, tif = resolve_side_order(_spec())
    assert side == "buy"
    assert (ot, tif) == ("LIMIT", "GOOD_TILL_TIME")


def test_resolve_side_order_short_only_sell():
    side, _ot, _tif = resolve_side_order(_spec(portfolio={"direction": "short_only"}))
    assert side == "sell"


def test_resolve_side_order_market_order_type():
    _side, ot, tif = resolve_side_order(
        _spec(execution={"venues": ["lighter"], "order_type": "market"})
    )
    assert (ot, tif) == ("MARKET", "IMMEDIATE_OR_CANCEL")


# ---- map_evaluation_to_draft ------------------------------------------------


def _draft(spec: StrategySpec, price=Decimal("100")):
    return map_evaluation_to_draft(
        live_agent_id=1, agent_id=1, strategy_version_id=1, environment="mainnet",
        spec=spec, evaluation=_eval(), market="ETH", market_id=2, price=price,
        meta=_meta(), strategy_run_id="run_abc", bar_timestamp=_TS, now=_TS,
    )


def test_limit_draft_price_is_close():
    d = _draft(_spec())
    assert d.order_type == "LIMIT"
    assert d.price == Decimal("100")


def test_market_draft_price_is_none():
    d = _draft(_spec(execution={"venues": ["lighter"], "order_type": "market"}))
    assert d.order_type == "MARKET"
    assert d.price is None


def test_buy_stop_and_take_profit_levels():
    d = _draft(_spec())  # long_only -> buy
    assert d.side == "buy"
    assert d.stop_price == Decimal("100") * (Decimal(1) - Decimal("0.05"))
    assert d.take_profit_price == Decimal("100") * (Decimal(1) + Decimal("0.1"))


def test_sell_stop_and_take_profit_levels():
    d = _draft(_spec(portfolio={"direction": "short_only"}))  # sell
    assert d.side == "sell"
    assert d.stop_price == Decimal("100") * (Decimal(1) + Decimal("0.05"))
    assert d.take_profit_price == Decimal("100") * (Decimal(1) - Decimal("0.1"))


def test_draft_metadata_fields():
    d = _draft(_spec())
    assert Decimal(0) <= d.confidence <= Decimal(1)
    assert d.approval_mode == "MANUAL"
    assert d.risk_decision_id is None
    assert d.strategy_run_id == "run_abc"
    assert d.market_snapshot_id == f"2:{_TS.isoformat()}"
    assert d.reduce_only is False
    assert isinstance(d.quantity, Decimal)
