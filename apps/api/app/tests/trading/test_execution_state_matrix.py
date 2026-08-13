"""Execution-state matrix (Plan 6 §6).

Exhaustively covers the distinct outcomes of a live submission and the venue
states discovered by reconciliation, proving the two load-bearing safety
invariants at every branch:

  * Only an AUTHORITATIVE venue response ever creates a ``venue_order_index`` -- a
    local signer HTTP 200 alone never does, and no id is ever synthesized.
  * A local signer 200 NEVER marks an order ``FILLED`` / creates a position; fills
    and terminal resolution come only from reconciliation against the venue. Every
    non-ack path leaves no synthetic fill or position behind.

Two boundaries are exercised:
  * the DISPATCH boundary (signer transport mocked with :class:`httpx.MockTransport`
    behind the ACTIVE route) for ack / rejection / unavailable / timeout-before /
    timeout-after (UNKNOWN) / replay (409) / duplicate idempotency / malformed /
    missing-venue-id;
  * the RECONCILIATION service (venue reads served from fixtures) for
    reconcile-from-UNKNOWN / partial fill / full fill / cancellation /
    reduce-only close.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.api import routes_live_execution as R
from app.database import get_session
from app.models import StrategyAgent
from app.services.auth import Principal, require_wallet_principal
from app.tests.trading.execution._support import seed_live_agent
from app.trading.domain.states import OrderState
from app.trading.models.execution import OrderIntent, VenueFill, VenueOrder
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.trading.reconciliation.service import Reconciler
from app.v1.live.authz import bind_owner, bind_subaccount
from app.v1.models import AgentVersion, User
from app.venues.lighter.client import LighterReadClient
from app.venues.lighter.config import lighter_base_url
from app.venues.lighter.read_gateway import LighterReadGateway
from app.venues.lighter.types import MarketMeta

FIX = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "lighter"
NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
OWNER = "0xowner"
ACCOUNT_INDEX = 42
MARKET_INDEX = 0
TOKEN = "s3cr3t-internal-token-value"

ETH = MarketMeta(
    market_id=MARKET_INDEX, symbol="ETH", status="active", size_decimals=4,
    price_decimals=2, min_base_amount=Decimal("0.0050"), min_quote_amount=Decimal("10"),
    taker_fee=Decimal("0"), maker_fee=Decimal("0"),
)


# =========================================================================== #
# Dispatch-boundary harness: ACTIVE route -> signer transport (MockTransport).
# =========================================================================== #
class _Settings:
    def __init__(self, *, lighter_environment="testnet",
                 signer_base_url="http://signer.internal:8000", signer_internal_token=TOKEN,
                 signer_request_ttl_ms=15000):
        self.lighter_environment = lighter_environment
        self.signer_base_url = signer_base_url
        self.signer_internal_token = SecretStr(signer_internal_token)
        self.signer_request_ttl_ms = signer_request_ttl_ms


def _seed_route(session: Session) -> None:
    user = User(wallet_address=OWNER.lower(), display_name="t")
    session.add(user)
    session.commit()
    session.refresh(user)
    sa = StrategyAgent(owner_address=OWNER.lower(), owner_user_id=user.id, name="A")
    session.add(sa)
    session.commit()
    session.refresh(sa)
    agent = LiveAgent(
        agent_id=sa.id, environment="testnet", state="ACTIVE",
        venue_account_index=ACCOUNT_INDEX, venue_api_key_index=1,
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    version = AgentVersion(agent_id=sa.id, version_number=1, strategy_config={})
    mandate = RiskMandateVersion(
        live_agent_id=agent.id, version_number=1, permitted_markets=["ETH"],
        normal_slippage_bps=Decimal("10"), max_emergency_slippage_bps=Decimal("50"),
        max_single_order_notional=Decimal("5000"),
    )
    session.add(version)
    session.add(mandate)
    session.commit()
    session.refresh(version)
    session.refresh(mandate)
    agent.active_strategy_version_id = version.id
    agent.active_mandate_version_id = mandate.id
    session.add(agent)
    session.commit()
    auth = EffectiveRiskAuthorization(
        live_agent_id=agent.id, mandate_version_id=mandate.id,
        authorized_at=NOW, idempotency_key=f"auth-{agent.id}", status="active",
    )
    session.add(auth)
    session.commit()
    bind_owner(session, live_agent_id=agent.id, owner_user_id=user.id, evidence="t", now=NOW)
    bind_subaccount(session, live_agent_id=agent.id, environment="testnet",
                    subaccount_index=ACCOUNT_INDEX, evidence="t", now=NOW)


class RouteHarness:
    def __init__(self, handler, *, settings: _Settings | None = None):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        _seed_route(self.session)
        self.settings = settings or _Settings()
        self.requests: list[httpx.Request] = []

        def _recording(request):
            self.requests.append(request)
            return handler(request)

        self.transport = httpx.MockTransport(_recording)
        api = FastAPI()
        api.include_router(R.router)

        def _session_override():
            yield self.session

        async def _http_override():
            client = httpx.AsyncClient(transport=self.transport)
            try:
                yield client
            finally:
                await client.aclose()

        api.dependency_overrides[get_session] = _session_override
        api.dependency_overrides[require_wallet_principal] = lambda: Principal(
            address=OWNER.lower(), scopes=frozenset({"*"}), session_id=1
        )
        api.dependency_overrides[R.provide_signer_http_client] = _http_override
        api.dependency_overrides[R.provide_signer_settings] = lambda: self.settings
        api.dependency_overrides[R.provide_market_meta_resolver] = lambda: (
            lambda market_id, symbol: ETH
        )
        self.client = TestClient(api, raise_server_exceptions=True)

    def submit(self, *, idempotency_key="matrix-1", **over):
        body = {
            "environment": "testnet", "account_index": ACCOUNT_INDEX, "api_key_index": 1,
            "market_index": MARKET_INDEX, "market": "ETH", "side": "buy",
            "order_type": "marketable_limit", "size": "0.5000", "price": "2005.00",
            "reduce_only": False, "expiry_ms": 1922000000000, "requested_ts": 1722000000000,
            "nonce": 0, "expected_pre_position": "0", "max_post_position": "1.0",
        }
        body.update(over)
        return self.client.post(
            "/v1/live/execution/orders", json=body,
            headers={"Idempotency-Key": idempotency_key},
        )

    def order_row(self):
        return self.session.exec(select(VenueOrder)).first()

    def intents(self):
        return list(self.session.exec(select(OrderIntent)).all())

    def fills(self):
        return list(self.session.exec(select(VenueFill)).all())


# --------------------------------------------------------------------------- #
# 1) Venue acknowledgement -> ACKNOWLEDGED, numeric venue id recorded, no fill.
# --------------------------------------------------------------------------- #
def test_venue_acknowledgement_records_venue_id_no_fill():
    h = RouteHarness(lambda r: httpx.Response(200, json={"venue_order_id": "777"}))
    resp = h.submit(idempotency_key="m-ack-key")
    assert resp.json()["dispatch_state"] == "ACKNOWLEDGED"
    order = h.order_row()
    assert order.state == OrderState.ACKNOWLEDGED.value
    # Authoritative numeric id -> recorded; and it is NOT a fill.
    assert order.venue_order_index == 777
    assert order.state != OrderState.FILLED.value
    assert order.cumulative_filled_qty == Decimal("0")
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 2) Venue rejection (403) -> DENIED, no advance, no id, no fill.
# --------------------------------------------------------------------------- #
def test_venue_rejection_denied_no_advance():
    h = RouteHarness(lambda r: httpx.Response(403, json={"detail": "environment must be testnet"}))
    resp = h.submit(idempotency_key="m-deny-key")
    assert resp.json()["dispatch_state"] == "DENIED"
    order = h.order_row()
    assert order.state == OrderState.POLICY_APPROVED.value
    assert order.venue_order_index is None
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 3) Signer unavailable (503 no key) -> UNAVAILABLE, safe-stop.
# --------------------------------------------------------------------------- #
def test_signer_unavailable_safe_stop():
    h = RouteHarness(lambda r: httpx.Response(503, json={"detail": "no api key configured"}))
    resp = h.submit(idempotency_key="m-unavail")
    assert resp.json()["dispatch_state"] == "UNAVAILABLE"
    order = h.order_row()
    assert order.state == OrderState.POLICY_APPROVED.value
    assert order.venue_order_index is None
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 4) Signer timeout BEFORE submission (connect timeout) -> UNKNOWN (reconcile).
# --------------------------------------------------------------------------- #
def test_timeout_before_submission_is_unknown():
    def _handler(r):
        raise httpx.ConnectTimeout("connect timed out", request=r)

    h = RouteHarness(_handler)
    resp = h.submit(idempotency_key="m-tob-key")
    data = resp.json()
    assert data["dispatch_state"] == "UNKNOWN"
    assert data["requires_reconciliation"] is True
    order = h.order_row()
    assert order.state == OrderState.UNKNOWN.value
    # Never a synthetic id / fill even though the request may not have been sent.
    assert order.venue_order_index is None
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 5) Timeout AFTER possible submission (read timeout) -> UNKNOWN (reconcile).
# --------------------------------------------------------------------------- #
def test_timeout_after_possible_submission_is_unknown():
    def _handler(r):
        raise httpx.ReadTimeout("read timed out", request=r)

    h = RouteHarness(_handler)
    resp = h.submit(idempotency_key="m-toa-key")
    data = resp.json()
    assert data["dispatch_state"] == "UNKNOWN"
    assert data["order_state"] == OrderState.UNKNOWN.value
    assert data["requires_reconciliation"] is True
    assert data["venue_order_id_external"] is None
    order = h.order_row()
    assert order.state == OrderState.UNKNOWN.value
    assert order.venue_order_index is None
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 6) Replay (signer 409) -> REPLAY -> UNKNOWN, never resubmit, no fill.
# --------------------------------------------------------------------------- #
def test_signer_replay_409_maps_to_unknown_no_fill():
    h = RouteHarness(lambda r: httpx.Response(409, json={"detail": "replayed idempotency_key"}))
    resp = h.submit(idempotency_key="m-replay")
    data = resp.json()
    assert data["dispatch_state"] == "REPLAY"
    assert data["order_state"] == OrderState.UNKNOWN.value
    assert data["requires_reconciliation"] is True
    assert len(h.requests) == 1  # exactly one transmission, no double-submit
    assert h.order_row().venue_order_index is None
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 7) Duplicate idempotency key -> returns existing, NO second signer call.
# --------------------------------------------------------------------------- #
def test_duplicate_idempotency_key_returns_existing_no_second_call():
    h = RouteHarness(lambda r: httpx.Response(200, json={"venue_order_id": "777"}))
    first = h.submit(idempotency_key="m-dup-key")
    second = h.submit(idempotency_key="m-dup-key")
    assert first.status_code == 200 and second.status_code == 200
    assert len(h.requests) == 1  # exactly ONE signer call total
    assert second.json()["duplicate"] is True
    assert second.json()["dispatch_state"] is None
    assert first.json()["order_intent_id"] == second.json()["order_intent_id"]
    assert len(h.intents()) == 1


# --------------------------------------------------------------------------- #
# 8) Malformed 2xx body -> ACKNOWLEDGED but NO synthetic id; reconcile required.
# --------------------------------------------------------------------------- #
def test_malformed_response_yields_ack_without_synthetic_id():
    h = RouteHarness(lambda r: httpx.Response(200, text="not-json-at-all"))
    resp = h.submit(idempotency_key="m-malformed")
    data = resp.json()
    assert data["dispatch_state"] == "ACKNOWLEDGED"
    assert data["requires_reconciliation"] is True
    order = h.order_row()
    # A 2xx is syntactic acceptance only: no numeric id, no fill, not FILLED.
    assert order.venue_order_index is None
    assert order.state != OrderState.FILLED.value
    assert h.fills() == []


# --------------------------------------------------------------------------- #
# 9) Missing venue order id in a 2xx -> ACKNOWLEDGED, no id synthesized.
# --------------------------------------------------------------------------- #
def test_missing_venue_order_id_no_synthesis():
    h = RouteHarness(lambda r: httpx.Response(200, json={"status": "accepted"}))
    resp = h.submit(idempotency_key="m-noid-key")
    data = resp.json()
    assert data["dispatch_state"] == "ACKNOWLEDGED"
    assert data["venue_order_id_external"] is None
    assert data["requires_reconciliation"] is True
    order = h.order_row()
    assert order.venue_order_index is None
    assert h.fills() == []


# =========================================================================== #
# Reconciliation-boundary harness: authoritative venue reads via fixtures.
# =========================================================================== #
def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class _StubReadAuth:
    def read_token(self, *, account_index: int, api_key_index: int) -> str:
        return "ro:test"


def _reconciler(routes: dict) -> Reconciler:
    def handler(request: httpx.Request) -> httpx.Response:
        for suffix, resp in routes.items():
            if request.url.path.endswith(suffix):
                return resp(request) if callable(resp) else resp
        return httpx.Response(200, json={"code": 200, "orders": [], "trades": [], "accounts": [
            {"account_index": 900001, "collateral": "1000", "available_balance": "1000",
             "total_asset_value": "1000", "positions": []}]})

    client = LighterReadClient(
        base_url=lighter_base_url("testnet"),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    gw = LighterReadGateway(client=client, read_auth=_StubReadAuth())
    return Reconciler(read_gateway=gw, freshness_limit_seconds=30.0)


@pytest.fixture()
def rsession():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _rorder(session, ctx, *, coid, state, side="buy", reduce_only=False,
            cumulative=Decimal("0"), market_id=0):
    intent = OrderIntent(
        live_agent_id=ctx.live_agent_id, venue_account_index=ctx.venue_account_index,
        strategy_version_id=ctx.strategy_version_id, mandate_version_id=ctx.mandate_version_id,
        effective_risk_authorization_id=ctx.effective_risk_authorization_id,
        market="ETH", market_id=market_id, side=side, reduce_only=reduce_only,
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
        state=state, payload_hash="h", cumulative_filled_qty=cumulative,
    )
    session.add(order)
    session.flush()
    return order


def _agent(session, ctx) -> LiveAgent:
    return session.get(LiveAgent, ctx.live_agent_id)


def _empty_orders():
    return httpx.Response(200, json={"code": 200, "orders": []})


def _empty_trades():
    return httpx.Response(200, json={"code": 200, "trades": []})


def _empty_account():
    return httpx.Response(200, json={"code": 200, "accounts": [
        {"account_index": 900001, "collateral": "1000", "available_balance": "1000",
         "total_asset_value": "1000", "positions": []}]})


def _trades(rows):
    return httpx.Response(200, json={"code": 200, "trades": rows})


def _inactive(rows):
    return httpx.Response(200, json={"code": 200, "orders": rows})


def _obd():
    return httpx.Response(200, json=_load("order_book_details.json"))


# --------------------------------------------------------------------------- #
# 10) Reconciliation resolves an UNKNOWN order from authoritative venue state.
# --------------------------------------------------------------------------- #
def test_reconciliation_resolves_unknown_to_filled(rsession):
    ctx = seed_live_agent(rsession, venue_account_index=ACCOUNT_INDEX)
    order = _rorder(rsession, ctx, coid=100002, state=OrderState.UNKNOWN.value)
    rsession.commit()
    rec = _reconciler({
        "orderBookDetails": _obd(),
        "accountActiveOrders": _empty_orders(),
        # venue reports order 100002 fully filled (status 3, remaining 0).
        "accountInactiveOrders": _inactive([
            {"order_index": 500002, "client_order_index": 100002, "market_index": 0, "market_id": 0, "is_ask": False, "price": "2005.00", "initial_base_amount": "0.5000", "remaining_base_amount": "0.0000", "type": "limit", "time_in_force": "immediate-or-cancel", "reduce_only": False, "status": "filled", "order_expiry": 1922000000000}]),
        "trades": _trades([
            {"trade_id": 800002, "market_index": 0, "market_id": 0, "price": "2005.00", "size": "0.5000", "timestamp": 1784301100000, "ask_account_id": 551, "bid_account_id": 42, "ask_id": 600001, "bid_id": 500002, "ask_client_id": 260642210, "bid_client_id": 100002, "is_maker_ask": False, "type": "trade"}]),
        "account": _empty_account(),
    })
    asyncio.run(rec.reconcile_agent(rsession, _agent(rsession, ctx), now=NOW))
    rsession.refresh(order)
    # UNKNOWN was resolved to FILLED by AUTHORITATIVE venue state (not a local 200).
    assert order.state == OrderState.FILLED.value
    assert order.final_venue_status == "filled"
    assert order.cumulative_filled_qty == Decimal("0.5")


# --------------------------------------------------------------------------- #
# 11) Partial fill: authoritative fills accrue while the order stays open.
# --------------------------------------------------------------------------- #
def test_partial_fill_accrues_without_terminal(rsession):
    # trades.json is captured from account 900001, and a trade row identifies our
    # side by matching account_index against ask_account_id/bid_account_id. Seed
    # to match the capture (as the reconciliation tests do) rather than the
    # module-wide ACCOUNT_INDEX, which appears on neither side of those rows.
    ctx = seed_live_agent(rsession, venue_account_index=900001)
    order = _rorder(rsession, ctx, coid=100003, state=OrderState.ACKNOWLEDGED.value)
    rsession.commit()
    rec = _reconciler({
        "orderBookDetails": _obd(),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _empty_orders(),
        "trades": _resp_trades(),  # 0.2 + 0.1 = 0.3 (dedup)
        "account": _empty_account(),
    })
    asyncio.run(rec.reconcile_agent(rsession, _agent(rsession, ctx), now=NOW))
    rsession.refresh(order)
    assert order.cumulative_filled_qty == Decimal("0.3")
    # Still open -- a partial fill is NOT terminal and NOT synthesized as FILLED.
    assert order.state == OrderState.ACKNOWLEDGED.value


def _resp_trades():
    return httpx.Response(200, json=_load("trades.json"))


# --------------------------------------------------------------------------- #
# 12) Full fill: venue status 3 + full trade -> FILLED, cumulative == size.
# --------------------------------------------------------------------------- #
def test_full_fill_marks_filled(rsession):
    ctx = seed_live_agent(rsession, venue_account_index=ACCOUNT_INDEX)
    order = _rorder(rsession, ctx, coid=100002, state=OrderState.ACKNOWLEDGED.value)
    rsession.commit()
    rec = _reconciler({
        "orderBookDetails": _obd(),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _inactive([
            {"order_index": 500002, "client_order_index": 100002, "market_index": 0, "market_id": 0, "is_ask": False, "price": "2005.00", "initial_base_amount": "0.5000", "remaining_base_amount": "0.0000", "type": "limit", "time_in_force": "immediate-or-cancel", "reduce_only": False, "status": "filled", "order_expiry": 1922000000000}]),
        "trades": _trades([
            {"trade_id": 800012, "market_index": 0, "market_id": 0, "price": "2005.00", "size": "0.5000", "timestamp": 1784301100000, "ask_account_id": 551, "bid_account_id": 42, "ask_id": 600001, "bid_id": 500002, "ask_client_id": 260642210, "bid_client_id": 100002, "is_maker_ask": False, "type": "trade"}]),
        "account": _empty_account(),
    })
    asyncio.run(rec.reconcile_agent(rsession, _agent(rsession, ctx), now=NOW))
    rsession.refresh(order)
    assert order.state == OrderState.FILLED.value
    assert order.cumulative_filled_qty == Decimal("0.5")


# --------------------------------------------------------------------------- #
# 13) Cancellation with no fills -> CANCELLED, zero filled, no synthetic fill.
# --------------------------------------------------------------------------- #
def test_cancellation_no_fills(rsession):
    ctx = seed_live_agent(rsession, venue_account_index=ACCOUNT_INDEX)
    order = _rorder(rsession, ctx, coid=100005, state=OrderState.ACKNOWLEDGED.value)
    rsession.commit()
    rec = _reconciler({
        "orderBookDetails": _obd(),
        "accountActiveOrders": _empty_orders(),
        # status 4 == cancelled; remaining unfilled.
        "accountInactiveOrders": _inactive([
            {"order_index": 500005, "client_order_index": 100005, "market_index": 0, "market_id": 0, "is_ask": False, "price": "2005.00", "initial_base_amount": "0.5000", "remaining_base_amount": "0.5000", "type": "limit", "time_in_force": "immediate-or-cancel", "reduce_only": False, "status": "canceled", "order_expiry": 1922000000000}]),
        "trades": _empty_trades(),
        "account": _empty_account(),
    })
    asyncio.run(rec.reconcile_agent(rsession, _agent(rsession, ctx), now=NOW))
    rsession.refresh(order)
    assert order.state == OrderState.CANCELLED.value
    assert order.cumulative_filled_qty == Decimal("0")
    assert order.remaining_cancelled_qty == Decimal("0.5")
    assert rsession.exec(select(VenueFill)).all() == []


# --------------------------------------------------------------------------- #
# 14) Reduce-only close: a reduce_only sell fills and nets the position to flat.
# --------------------------------------------------------------------------- #
def test_reduce_only_close_nets_position_flat(rsession):
    ctx = seed_live_agent(rsession, venue_account_index=ACCOUNT_INDEX)
    # A prior long: a filled buy of 0.5 (seeded as already resolved).
    _rorder(rsession, ctx, coid=100010, state=OrderState.FILLED.value, side="buy",
            cumulative=Decimal("0.5"))
    # The reduce-only sell that closes it, resolved via reconciliation.
    close = _rorder(rsession, ctx, coid=100011, state=OrderState.ACKNOWLEDGED.value,
                    side="sell", reduce_only=True)
    rsession.commit()
    rec = _reconciler({
        "orderBookDetails": _obd(),
        "accountActiveOrders": _empty_orders(),
        "accountInactiveOrders": _inactive([
            {"order_index": 500011, "client_order_index": 100011, "market_index": 0, "market_id": 0, "is_ask": True, "price": "2005.00", "initial_base_amount": "0.5000", "remaining_base_amount": "0.0000", "type": "limit", "time_in_force": "immediate-or-cancel", "reduce_only": True, "status": "filled", "order_expiry": 1922000000000}]),
        "trades": _trades([
            {"trade_id": 800021, "market_index": 0, "market_id": 0, "price": "2005.00", "size": "0.5000", "timestamp": 1784301100000, "ask_account_id": 42, "bid_account_id": 551, "ask_id": 500011, "bid_id": 600001, "ask_client_id": 100011, "bid_client_id": 260642210, "is_maker_ask": False, "type": "trade"}]),
        "account": _empty_account(),  # venue reports flat -> must agree with local
    })
    result = asyncio.run(rec.reconcile_agent(rsession, _agent(rsession, ctx), now=NOW))
    rsession.refresh(close)
    assert close.state == OrderState.FILLED.value
    assert close.cumulative_filled_qty == Decimal("0.5")
    # Long (+0.5) closed by the reduce-only sell (-0.5) -> net flat, agrees with the
    # venue's empty position set, so exposure is not blocked by a position mismatch.
    from app.trading.reconciliation.diff import POSITION_MISMATCH

    assert all(i.reason != POSITION_MISMATCH for i in result.incidents)
