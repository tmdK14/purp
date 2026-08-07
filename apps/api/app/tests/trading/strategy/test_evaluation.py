"""Tests for the deterministic non-submitting evaluation engine (Plan 7, 3B)."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, func, select

import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import StrategyAgent
from app.services.strategy_compiler import Bar
from app.trading.models.immutability import ImmutableRecordError
from app.trading.models.live_agent import LiveAgent
from app.trading.models.proposals import TradeProposal
from app.trading.models.strategy_runs import (
    StrategyRun,
    StrategyRunStatus,
    StrategySignal,
)
from app.trading.strategy.evaluation import MarketData, evaluate_agent
from app.trading.strategy.spec_loader import load_active_spec
from app.venues.lighter.types import MarketMeta

_NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)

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


def _never_enter_spec():
    d = copy.deepcopy(_SPEC_DICT)
    d["entry"]["conditions"][0]["right"] = {"constant": 1e18}
    return d


def _meta() -> MarketMeta:
    return MarketMeta(
        market_id=2, symbol="ETH", status="active", size_decimals=3,
        price_decimals=2, min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("1"), taker_fee=Decimal("0.0005"),
        maker_fee=Decimal("0.0002"),
    )


def _bars(n: int = 3, close: float = 100.0) -> list[Bar]:
    return [
        Bar(timestamp=_NOW - timedelta(hours=n - 1 - i), close=close)
        for i in range(n)
    ]


def _market_data(bars=None) -> list[MarketData]:
    return [MarketData(symbol="ETH", market_id=2,
                       bars=_bars() if bars is None else bars, meta=_meta())]


def _session() -> Session:
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    return Session(eng)


def _seed(session: Session, *, config) -> LiveAgent:
    sa = StrategyAgent(owner_address="0xo", owner_user_id=1, name="A",
                       owner_wallet_address="0xo")
    session.add(sa)
    session.commit()
    session.refresh(sa)
    from app.v1.models import AgentVersion
    av = AgentVersion(agent_id=sa.id, version_number=1, strategy_config=config)
    session.add(av)
    session.commit()
    session.refresh(av)
    la = LiveAgent(agent_id=sa.id, environment="mainnet", state="DRAFT",
                   active_strategy_version_id=av.id)
    session.add(la)
    session.commit()
    session.refresh(la)
    return la


def test_always_enter_completed_with_proposal():
    session = _session()
    la = _seed(session, config=copy.deepcopy(_SPEC_DICT))
    loaded = load_active_spec(session, la)
    outcome = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                             market_data=_market_data(), now=_NOW)
    assert outcome.created is True
    assert outcome.run.status == StrategyRunStatus.COMPLETED.value
    assert outcome.run.markets_evaluated == 1
    assert outcome.run.signals_emitted == 1
    assert outcome.run.proposals_created == 1
    assert len(outcome.signals) == 1
    sig = outcome.signals[0]
    assert sig.should_enter is True
    assert sig.proposal_id is not None
    # The created proposal is non-submitting.
    prop = session.exec(
        select(TradeProposal).where(TradeProposal.proposal_id == sig.proposal_id)
    ).one()
    assert prop.state == "PROPOSED"
    assert prop.prepared_preview_json["submission_disabled"] is True


def test_never_enter_no_proposal():
    session = _session()
    la = _seed(session, config=_never_enter_spec())
    loaded = load_active_spec(session, la)
    outcome = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                             market_data=_market_data(), now=_NOW)
    assert outcome.run.status == StrategyRunStatus.COMPLETED.value
    assert outcome.run.signals_emitted == 0
    assert outcome.run.proposals_created == 0
    assert len(outcome.signals) == 1
    assert outcome.signals[0].should_enter is False
    assert outcome.signals[0].proposal_id is None
    assert session.exec(select(func.count()).select_from(TradeProposal)).one() == 0


def test_idempotent_rerun():
    session = _session()
    la = _seed(session, config=copy.deepcopy(_SPEC_DICT))
    loaded = load_active_spec(session, la)
    first = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                           market_data=_market_data(), now=_NOW)
    second = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                            market_data=_market_data(), now=_NOW)
    assert second.created is False
    assert second.run.run_id == first.run.run_id
    assert session.exec(select(func.count()).select_from(TradeProposal)).one() == 1
    assert session.exec(select(func.count()).select_from(StrategyRun)).one() == 1


def test_insufficient_bars_no_data():
    session = _session()
    la = _seed(session, config=copy.deepcopy(_SPEC_DICT))
    loaded = load_active_spec(session, la)
    outcome = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                             market_data=[MarketData(symbol="ETH", market_id=2,
                                                     bars=[], meta=_meta())],
                             now=_NOW)
    assert outcome.run.status == StrategyRunStatus.NO_DATA.value
    assert outcome.run.markets_evaluated == 0


def test_determinism_across_fresh_dbs():
    def run_once():
        session = _session()
        la = _seed(session, config=copy.deepcopy(_SPEC_DICT))
        loaded = load_active_spec(session, la)
        outcome = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                                 market_data=_market_data(), now=_NOW)
        prop = session.exec(select(TradeProposal)).one()
        return outcome.run.run_id, prop.proposal_id

    a = run_once()
    b = run_once()
    assert a == b


def test_strategy_run_is_append_only():
    session = _session()
    la = _seed(session, config=copy.deepcopy(_SPEC_DICT))
    loaded = load_active_spec(session, la)
    outcome = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                             market_data=_market_data(), now=_NOW)
    outcome.run.status = StrategyRunStatus.STALE.value
    session.add(outcome.run)
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()


def test_strategy_signal_is_append_only():
    session = _session()
    la = _seed(session, config=copy.deepcopy(_SPEC_DICT))
    loaded = load_active_spec(session, la)
    outcome = evaluate_agent(session, live_agent=la, loaded_spec=loaded,
                             market_data=_market_data(), now=_NOW)
    sig = outcome.signals[0]
    sig.rationale = "tampered"
    session.add(sig)
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()
