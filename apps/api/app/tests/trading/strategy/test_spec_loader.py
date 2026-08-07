"""Tests for load_active_spec fail-closed behavior (Plan 7, Phase 3B)."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import StrategyAgent
from app.trading.models.live_agent import LiveAgent
from app.trading.strategy.spec_loader import LoadedSpec, load_active_spec
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.models import AgentVersion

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


def _session() -> Session:
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    return Session(eng)


def _seed_agent(session: Session, *, config, with_version: bool = True) -> LiveAgent:
    sa = StrategyAgent(owner_address="0xo", owner_user_id=1, name="A",
                       owner_wallet_address="0xo")
    session.add(sa)
    session.commit()
    session.refresh(sa)
    version_id = None
    if with_version:
        av = AgentVersion(agent_id=sa.id, version_number=1, strategy_config=config)
        session.add(av)
        session.commit()
        session.refresh(av)
        version_id = av.id
    la = LiveAgent(agent_id=sa.id, environment="mainnet", state="DRAFT",
                   active_strategy_version_id=version_id)
    session.add(la)
    session.commit()
    session.refresh(la)
    return la


def test_valid_config_returns_loaded_spec():
    session = _session()
    la = _seed_agent(session, config=copy.deepcopy(_SPEC_DICT))
    loaded = load_active_spec(session, la)
    assert isinstance(loaded, LoadedSpec)
    assert loaded.spec_hash
    assert loaded.agent_version.id == la.active_strategy_version_id


def test_no_active_version_is_spec_invalid():
    session = _session()
    la = _seed_agent(session, config={}, with_version=False)
    assert la.active_strategy_version_id is None
    with pytest.raises(LiveApiError) as exc:
        load_active_spec(session, la)
    assert exc.value.code is LiveErrorCode.STRATEGY_SPEC_INVALID


def test_invalid_config_is_spec_invalid():
    session = _session()
    la = _seed_agent(session, config={"bad": 1})
    with pytest.raises(LiveApiError) as exc:
        load_active_spec(session, la)
    assert exc.value.code is LiveErrorCode.STRATEGY_SPEC_INVALID


def test_missing_version_row_is_spec_invalid():
    session = _session()
    la = _seed_agent(session, config=copy.deepcopy(_SPEC_DICT))
    # Point at a non-existent version id.
    la.active_strategy_version_id = 99999
    session.add(la)
    session.commit()
    with pytest.raises(LiveApiError) as exc:
        load_active_spec(session, la)
    assert exc.value.code is LiveErrorCode.STRATEGY_SPEC_INVALID
