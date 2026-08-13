"""Authoritative reconciliation tests (Plan 2).

Local ledger rows are seeded directly; venue state is served from fixtures via
httpx.MockTransport. Asserts exactly-once fill ingestion, reordered-fill
safety, partial-fill-then-cancel accounting, typed mismatch incidents, and
UNKNOWN/stale-data exposure blocking.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
from app.tests.signer.support import DeterministicTestSigner  # noqa: F401  (ensure import graph ok)
from app.tests.trading.execution._support import seed_live_agent
from app.trading.domain.states import OrderState
from app.trading.models.execution import OrderIntent, VenueFill, VenueOrder
from app.trading.models.live_agent import LiveAgent
from app.trading.reconciliation.diff import ORDER_MISMATCH, POSITION_MISMATCH, STALE_DATA, UNKNOWN_ORDER
from app.trading.reconciliation.service import Reconciler
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.config import lighter_base_url
from app.venues.lighter.read_gateway import LighterReadGateway

FIX = pathlib.Path(__file__).resolve().parents[2] / "fixtures" / "lighter"
NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class StubReadAuth:
    def read_token(self, *, account_index: int, api_key_index: int) -> str:
        return "ro:test"


def _reconciler(routes: dict) -> Reconciler:
    """routes maps endpoint suffix -> callable(request)->httpx.Response."""
    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, resp in routes.items():
            if request.url.path.endswith(suffix):
                return resp(request) if callable(resp) else resp
        return httpx.Response(200, json={"code": 200, "orders": [], "trades": [], "accounts": [{"account_index": 900001, "collateral": "0", "available_balance": "0", "total_asset_value": "0", "positions": []}]})

    client = LighterReadClient(
        base_url=lighter_base_url("testnet"),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    gw = LighterReadGateway(client=client, read_auth=StubReadAuth())
    return Reconciler(read_gateway=gw, freshness_limit_seconds=30.0)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _order(session, ctx, *, coid, state, side="buy", market_id=0):
    intent = OrderIntent(
        live_agent_id=ctx.live_agent_id, venue_account_index=ctx.venue_account_index,
        strategy_version_id=ctx.strategy_version_id, mandate_version_id=ctx.mandate_version_id,
        effective_risk_authorization_id=ctx.effective_risk_authorization_id,
        market="ETH", market_id=market_id, side=side, reduce_only=False,
        quantity=Decimal("0.5"), limit_price=Decimal("2005"), slippage_bps=Decimal("10"),
        expected_pre_position=Decimal("0"), max_post_position=Decimal("1"),
        client_order_index=coid, order_expiry_ms=1922000000000,
        idempotency_key=f"i-{coid}", correlation_id="c", environment="testnet",
    )
    session.add(intent)
    session.flush()
    order = VenueOrder(
        order_intent_id=intent.id, live_agent_id=ctx.live_agent_id,
        venue_account_index=ctx.venue_account_index, client_order_index=coid,
        state=state, payload_hash="h",
    )
    session.add(order)
    session.flush()
    return order


def _resp(name):
    return httpx.Response(200, json=_load(name))


def _empty_orders():
    return httpx.Response(200, json={"code": 200, "orders": []})


def _empty_trades():
    return httpx.Response(200, json={"code": 200, "trades": []})


def _empty_account():
    return httpx.Response(200, json={"code": 200, "accounts": [
        {"account_index": 900001, "collateral": "1000", "available_balance": "1000",
         "total_asset_value": "1000", "positions": []}]})


def _agent(session, ctx) -> LiveAgent:
    return session.get(LiveAgent, ctx.live_agent_id)


def test_unknown_order_blocks_exposure(session):
    ctx = seed_live_agent(session)
    _order(session, ctx, coid=100001, state=OrderState.UNKNOWN.value)
    session.commit()
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
        "account": _empty_account(),
    })
    result = asyncio.run(rec.reconcile_agent(session, _agent(session, ctx), now=NOW))
    assert result.exposure_change_allowed is False
    assert any(i.reason == UNKNOWN_ORDER for i in result.incidents)


def test_duplicate_and_reordered_fills_apply_once(session):
    # trades.json is captured from account 900001; seed to match.
    ctx = seed_live_agent(session, venue_account_index=900001)
    _order(session, ctx, coid=100003, state=OrderState.ACKNOWLEDGED.value)
    session.commit()
    # trades.json has fills 700001, 700002, and a duplicate of 700001 (reordered).
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _resp("trades.json"),
        "account": _empty_account(),
    })
    asyncio.run(rec.reconcile_agent(session, _agent(session, ctx), now=NOW))
    fills = session.exec(select(VenueFill)).all()
    assert len(fills) == 2  # 700001 ingested once despite duplicate delivery
    order = session.exec(select(VenueOrder)).first()
    # 2000 + 1000 ticks at size_decimals 4 → 0.2 + 0.1 = 0.3
    assert order.cumulative_filled_qty == Decimal("0.3")


def test_partial_fill_then_cancel_keeps_filled_quantity(session):
    # trades.json is captured from account 900001; seed to match.
    ctx = seed_live_agent(session, venue_account_index=900001)
    order = _order(session, ctx, coid=100003, state=OrderState.ACKNOWLEDGED.value)
    session.commit()
    # inactive order 100003 has status 10 (NotEnoughLiquidity cancel) remaining 2000.
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _resp("account_inactive_orders.json"),
        "trades": _resp("trades.json"),
        "account": _empty_account(),
    })
    asyncio.run(rec.reconcile_agent(session, _agent(session, ctx), now=NOW))
    session.refresh(order)
    assert order.state == OrderState.CANCELLED.value
    assert order.cumulative_filled_qty == Decimal("0.3")  # nonzero filled remains
    # remaining is a Decimal size, not raw ticks: 2000 ticks @ size_decimals 4 = 0.2
    assert order.remaining_cancelled_qty == Decimal("0.2")


def test_externally_closed_position_is_mismatch(session):
    ctx = seed_live_agent(session)
    # Local order fully filled → we think we hold a long; venue reports flat.
    order = _order(session, ctx, coid=100002, state=OrderState.FILLED.value)
    order.cumulative_filled_qty = Decimal("0.5")
    session.add(order)
    session.commit()
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
        "account": _empty_account(),  # no positions
    })
    result = asyncio.run(rec.reconcile_agent(session, _agent(session, ctx), now=NOW))
    assert result.exposure_change_allowed is False
    assert any(i.reason == POSITION_MISMATCH for i in result.incidents)


def test_external_position_increase_is_mismatch(session):
    ctx = seed_live_agent(session)
    order = _order(session, ctx, coid=100002, state=OrderState.FILLED.value)
    order.cumulative_filled_qty = Decimal("0.5")
    session.add(order)
    session.commit()
    # Venue reports a LARGER long than our fills imply.
    def account(request):
        return httpx.Response(200, json={"code": 200, "accounts": [{
            "account_index": 900001, "collateral": "1000", "available_balance": "1000",
            "total_asset_value": "1000", "positions": [
                {"market_id": 0, "symbol": "ETH", "sign": 1, "position": "0.9",
                 "avg_entry_price": "2000", "position_value": "1800",
                 "unrealized_pnl": "0", "liquidation_price": "1400"}]}]})
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
        "account": account,
    })
    result = asyncio.run(rec.reconcile_agent(session, _agent(session, ctx), now=NOW))
    assert result.exposure_change_allowed is False
    assert any(i.reason == POSITION_MISMATCH for i in result.incidents)


def test_order_mismatch_when_venue_has_untracked_open_order(session):
    ctx = seed_live_agent(session)
    session.commit()
    def active(request):
        return httpx.Response(200, json={"code": 200, "orders": [
            {"order_index": 500099, "client_order_index": 424242, "market_index": 0,
             "is_ask": False, "price": "2005.00", "initial_base_amount": "0.5000",
             "remaining_base_amount": "0.5000", "type": "limit",
             "time_in_force": "immediate-or-cancel",
             "reduce_only": False, "status": "open", "order_expiry": 1922000000000}]})
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": active,
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
        "account": _empty_account(),
    })
    result = asyncio.run(rec.reconcile_agent(session, _agent(session, ctx), now=NOW))
    assert result.exposure_change_allowed is False
    assert any(i.reason == ORDER_MISMATCH for i in result.incidents)


def test_stale_market_data_blocks(session):
    ctx = seed_live_agent(session)
    session.commit()
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
        "account": _empty_account(),
    })
    result = asyncio.run(
        rec.reconcile_agent(
            session, _agent(session, ctx), now=NOW, market_data_age_seconds=120.0
        )
    )
    assert result.exposure_change_allowed is False
    assert any(i.reason == STALE_DATA for i in result.incidents)


def test_balance_divergence_records_warning_without_blocking(session):
    from app.trading.reconciliation.diff import BALANCE_MISMATCH

    ctx = seed_live_agent(session)
    session.commit()
    agent = _agent(session, ctx)

    def account_collateral(value):
        def h(request):
            return httpx.Response(200, json={"code": 200, "accounts": [{
                "account_index": 900001, "collateral": value,
                "available_balance": value, "total_asset_value": value,
                "positions": []}]})
        return h

    common = {
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
    }
    # First pass records a balance snapshot (1000); no prior to compare against.
    r1 = _reconciler({**common, "account": account_collateral("1000")})
    res1 = asyncio.run(r1.reconcile_agent(session, agent, now=NOW, market_data_age_seconds=1.0))
    assert all(i.reason != BALANCE_MISMATCH for i in res1.incidents)
    # Second pass sees a divergent collateral -> BALANCE_MISMATCH (warning), but
    # a balance warning alone does not block exposure.
    r2 = _reconciler({**common, "account": account_collateral("1234")})
    res2 = asyncio.run(r2.reconcile_agent(session, agent, now=NOW, market_data_age_seconds=1.0))
    assert any(i.reason == BALANCE_MISMATCH and i.severity == "warning" for i in res2.incidents)
    assert res2.exposure_change_allowed is True


def test_clean_state_allows_exposure(session):
    ctx = seed_live_agent(session)
    session.commit()
    rec = _reconciler({
        "orderBookDetails": _resp("order_book_details.json"),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _empty_trades(),
        "account": _empty_account(),
    })
    result = asyncio.run(
        rec.reconcile_agent(
            session, _agent(session, ctx), now=NOW, market_data_age_seconds=1.0
        )
    )
    assert result.exposure_change_allowed is True
    assert result.incidents == ()
