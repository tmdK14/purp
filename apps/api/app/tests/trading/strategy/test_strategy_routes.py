"""Route tests for /v1/live strategy evaluation (Plan 7, Phase 3B)."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import func, select

from app.database import get_session
from app.services.auth import Principal, require_wallet_principal
from app.services.strategy_compiler import Bar
from app.tests.trading.live._harness import Harness
from app.trading.models.proposals import TradeProposal
from app.trading.models.strategy_runs import StrategyRun
from app.trading.strategy.evaluation import MarketData
from app.v1.live.routes_strategy import provide_market_data_builder, router
from app.v1.models import AgentVersion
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


def _meta() -> MarketMeta:
    return MarketMeta(
        market_id=2, symbol="ETH", status="active", size_decimals=3,
        price_decimals=2, min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("1"), taker_fee=Decimal("0.0005"),
        maker_fee=Decimal("0.0002"),
    )


def _bars() -> list[Bar]:
    return [Bar(timestamp=_NOW - timedelta(hours=2 - i), close=100.0)
            for i in range(3)]


def _synthetic_builder():
    def _build(session, spec):
        return [MarketData(symbol="ETH", market_id=2, bars=_bars(), meta=_meta())]
    return _build


@pytest.fixture()
def h():
    return Harness(router)


def _seed_agent_with_version(h, *, address="0xowner", config=None):
    uid = h.seed_user(address=address)
    aid = h.seed_agent(owner_user_id=uid, owner_address=address, environment="mainnet")
    from app.trading.models.live_agent import LiveAgent
    la = h.session.get(LiveAgent, aid)
    if config is not None:
        av = AgentVersion(agent_id=la.agent_id, version_number=1, strategy_config=config)
        h.session.add(av)
        h.session.commit()
        h.session.refresh(av)
        la.active_strategy_version_id = av.id
        h.session.add(la)
        h.session.commit()
    return uid, aid


def _client(h, *, address="0xowner", builder=_synthetic_builder):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: (yield h.session)
    app.dependency_overrides[require_wallet_principal] = lambda: Principal(
        address=address.lower(), scopes=frozenset({"*"}), session_id=1)
    if builder is not None:
        app.dependency_overrides[provide_market_data_builder] = builder
    return TestClient(app, raise_server_exceptions=True)


def test_evaluate_creates_run_signals_and_proposal(h):
    _uid, aid = _seed_agent_with_version(h, config=copy.deepcopy(_SPEC_DICT))
    c = _client(h)
    r = c.post(f"/v1/live/agents/{aid}/strategy/evaluate",
               headers={"Idempotency-Key": "eval-key-0001"})
    assert r.status_code == 200
    body = r.json()
    assert body["run"]["status"] == "COMPLETED"
    assert body["run"]["signals_emitted"] == 1
    assert body["run"]["proposals_created"] == 1
    assert len(body["signals"]) == 1
    assert body["signals"][0]["proposal_id"] is not None
    assert body["signals"][0]["should_enter"] is True


def test_evaluate_idempotent_replay(h):
    _uid, aid = _seed_agent_with_version(h, config=copy.deepcopy(_SPEC_DICT))
    c = _client(h)
    hdr = {"Idempotency-Key": "eval-key-replay"}
    r1 = c.post(f"/v1/live/agents/{aid}/strategy/evaluate", headers=hdr)
    r2 = c.post(f"/v1/live/agents/{aid}/strategy/evaluate", headers=hdr)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["run"]["run_id"] == r2.json()["run"]["run_id"]
    assert h.session.exec(select(func.count()).select_from(StrategyRun)).one() == 1
    assert h.session.exec(select(func.count()).select_from(TradeProposal)).one() == 1


def test_list_and_get_run(h):
    _uid, aid = _seed_agent_with_version(h, config=copy.deepcopy(_SPEC_DICT))
    c = _client(h)
    r = c.post(f"/v1/live/agents/{aid}/strategy/evaluate",
               headers={"Idempotency-Key": "eval-key-list"})
    run_id = r.json()["run"]["run_id"]

    lst = c.get(f"/v1/live/agents/{aid}/strategy/runs")
    assert lst.status_code == 200
    data = lst.json()
    assert data["total"] == 1
    assert data["limit"] >= 1 and data["offset"] == 0
    assert data["items"][0]["run_id"] == run_id

    detail = c.get(f"/v1/live/agents/{aid}/strategy/runs/{run_id}")
    assert detail.status_code == 200
    dd = detail.json()
    assert dd["run"]["run_id"] == run_id
    assert len(dd["signals"]) == 1


def test_get_missing_run_404(h):
    _uid, aid = _seed_agent_with_version(h, config=copy.deepcopy(_SPEC_DICT))
    c = _client(h)
    r = c.get(f"/v1/live/agents/{aid}/strategy/runs/run_does_not_exist")
    assert r.status_code == 404


def test_spec_invalid_agent_returns_422(h):
    # Agent without an active strategy version.
    _uid, aid = _seed_agent_with_version(h, config=None)
    c = _client(h)
    r = c.post(f"/v1/live/agents/{aid}/strategy/evaluate",
               headers={"Idempotency-Key": "eval-key-invalid"})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "STRATEGY_SPEC_INVALID"


def test_default_builder_no_markets_returns_no_data(h):
    # No venues/markets seeded -> default builder resolves nothing -> NO_DATA run.
    _uid, aid = _seed_agent_with_version(h, config=copy.deepcopy(_SPEC_DICT))
    c = _client(h, builder=None)  # use the real default builder
    r = c.post(f"/v1/live/agents/{aid}/strategy/evaluate",
               headers={"Idempotency-Key": "eval-key-default"})
    assert r.status_code == 200
    assert r.json()["run"]["status"] == "NO_DATA"
    assert r.json()["run"]["markets_evaluated"] == 0


def test_cross_owner_denied(h):
    _uid, aid = _seed_agent_with_version(h, config=copy.deepcopy(_SPEC_DICT))
    h.seed_user(address="0xattacker")
    c = _client(h, address="0xattacker")
    r = c.post(f"/v1/live/agents/{aid}/strategy/evaluate",
               headers={"Idempotency-Key": "eval-key-attacker"})
    assert r.status_code in (403, 404)
