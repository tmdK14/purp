"""ACTIVE testnet live-execution route -> signer dispatch wiring (Plan 6A).

Proves the full path is wired: an authenticated POST reaches the
:class:`~app.trading.execution.live_submission.LiveSubmissionCoordinator`, which
persists a durable command and then calls
:class:`~app.trading.execution.signer_dispatch.SignerDispatchClient`, which issues
an authenticated HTTP call to the private signer (simulated with
:class:`httpx.MockTransport` -- no real network).

The signer's DISTINCT typed responses map onto the real order state machine and
the durable ``OrderIntent`` / ``VenueOrder`` ledger. NONE of them fabricates a
venue order id or a fill: a local HTTP 200 is not a venue ack, and only a
signer-returned acknowledgement advances the order to ACKNOWLEDGED.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401  registers tables + immutability guard
import app.v1.models  # noqa: F401
from app.api import routes_live_execution as R
from app.database import get_session
from app.models import StrategyAgent
from app.services.auth import Principal, require_wallet_principal
from app.trading.domain.states import OrderState
from app.trading.models.execution import OrderIntent, VenueFill, VenueOrder
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.v1.live.authz import bind_owner, bind_subaccount
from app.v1.models import AgentVersion, User
from app.venues.lighter.types import MarketMeta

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


class _Settings:
    """Duck-typed signer settings (mirrors the dispatch client's + gate's needs).

    Mainnet-arming attrs default to the UNARMED sentinels so an unqualified mainnet
    is refused; a fully-armed mainnet deployment sets all four explicitly.
    """

    def __init__(
        self, *, lighter_environment="testnet",
        signer_base_url="http://signer.internal:8000", signer_internal_token=TOKEN,
        signer_request_ttl_ms=15000, environment="development",
        live_submission_enabled=False, mainnet_account_index=-1,
        mainnet_api_key_index=-1,
    ) -> None:
        self.lighter_environment = lighter_environment
        self.signer_base_url = signer_base_url
        self.signer_internal_token = SecretStr(signer_internal_token)
        self.signer_request_ttl_ms = signer_request_ttl_ms
        self.environment = environment
        self.live_submission_enabled = live_submission_enabled
        self.mainnet_account_index = mainnet_account_index
        self.mainnet_api_key_index = mainnet_api_key_index


def _armed_mainnet_settings(**overrides) -> _Settings:
    params = dict(
        lighter_environment="mainnet", environment="production",
        live_submission_enabled=True, mainnet_account_index=0,
        mainnet_api_key_index=3,
    )
    params.update(overrides)
    return _Settings(**params)


def _seed(session: Session, *, environment: str = "testnet") -> None:
    """Seed an owner, agent, active versions, mandate, and risk authorization.

    ``environment`` lets a test seed a testnet OR a mainnet agent so the route can
    be exercised for either venue binding.
    """
    user = User(wallet_address=OWNER.lower(), display_name="t")
    session.add(user)
    session.commit()
    session.refresh(user)

    sa = StrategyAgent(owner_address=OWNER.lower(), owner_user_id=user.id, name="A")
    session.add(sa)
    session.commit()
    session.refresh(sa)

    agent = LiveAgent(
        agent_id=sa.id, environment=environment, state="ACTIVE",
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

    # Bind the active governance versions onto the operational row.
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

    bind_owner(session, live_agent_id=agent.id, owner_user_id=user.id,
               evidence="test", now=NOW)
    bind_subaccount(session, live_agent_id=agent.id, environment=environment,
                    subaccount_index=ACCOUNT_INDEX, evidence="test", now=NOW)


class Harness:
    """Builds the app with the route mounted and all edges injected/overridden."""

    def __init__(self, handler, *, settings: _Settings | None = None,
                 environment: str = "testnet"):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        _seed(self.session, environment=environment)
        self.settings = settings or _Settings()
        self.requests: list[httpx.Request] = []

        def _recording(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        self.transport = httpx.MockTransport(_recording)

        app = FastAPI()
        app.include_router(R.router)

        def _session_override():
            yield self.session

        async def _http_override():
            client = httpx.AsyncClient(transport=self.transport)
            try:
                yield client
            finally:
                await client.aclose()

        app.dependency_overrides[get_session] = _session_override
        app.dependency_overrides[require_wallet_principal] = lambda: Principal(
            address=OWNER.lower(), scopes=frozenset({"*"}), session_id=1
        )
        app.dependency_overrides[R.provide_signer_http_client] = _http_override
        app.dependency_overrides[R.provide_signer_settings] = lambda: self.settings
        app.dependency_overrides[R.provide_market_meta_resolver] = lambda: (
            lambda market_id, symbol: ETH
        )
        self.client = TestClient(app, raise_server_exceptions=True)

    def submit(self, *, idempotency_key="idem-route-1", **over):
        body = {
            "environment": "testnet",
            "account_index": ACCOUNT_INDEX,
            "api_key_index": 1,
            "market_index": MARKET_INDEX,
            "market": "ETH",
            "side": "buy",
            "order_type": "marketable_limit",
            "size": "0.5000",
            "price": "2005.00",
            "reduce_only": False,
            "expiry_ms": 1922000000000,
            "requested_ts": 1722000000000,
            "nonce": 42,
            "expected_pre_position": "0",
            "max_post_position": "1.0",
        }
        body.update(over)
        return self.client.post(
            "/v1/live/execution/orders",
            json=body,
            headers={"Idempotency-Key": idempotency_key},
        )

    def order_row(self) -> VenueOrder | None:
        return self.session.exec(select(VenueOrder)).first()

    def intents(self) -> list[OrderIntent]:
        return list(self.session.exec(select(OrderIntent)).all())

    def fills(self) -> list[VenueFill]:
        return list(self.session.exec(select(VenueFill)).all())


# --------------------------------------------------------------------------- #
# route -> coordinator -> dispatch -> signer HTTP (the wiring proof)
# --------------------------------------------------------------------------- #
def test_route_reaches_signer_with_token_and_create_order_body() -> None:
    captured: dict = {}

    def _handler(request):
        import json

        captured["url"] = str(request.url)
        captured["token"] = request.headers.get("x-internal-token")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"venue_order_id": "777"})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.status_code == 200, resp.text

    # The signer WAS contacted exactly once, authenticated, with a create-order body.
    assert len(h.requests) == 1
    assert captured["url"].endswith("/v1/order")
    assert captured["token"] == TOKEN
    assert captured["body"]["operation"] == "create_order"
    assert captured["body"]["payload"]["market"] == "ETH"
    assert captured["body"]["environment"] == "testnet"

    data = resp.json()
    assert data["dispatch_state"] == "ACKNOWLEDGED"
    assert data["order_state"] == OrderState.ACKNOWLEDGED.value
    assert data["venue_order_id_external"] == "777"
    assert data["duplicate"] is False


def test_signer_2xx_venue_ack_moves_order_to_acknowledged_no_fill() -> None:
    def _handler(request):
        return httpx.Response(200, json={"venue_order_id": "777"})

    h = Harness(_handler)
    h.submit()
    order = h.order_row()
    assert order.state == OrderState.ACKNOWLEDGED.value
    # Only a signer-returned venue id is recorded -- never synthesized.
    assert order.venue_order_index == 777
    assert order.acknowledged_at is not None
    # A 2xx is a syntactic ack, NOT a fill.
    assert order.cumulative_filled_qty == Decimal("0")
    assert h.fills() == []


def test_durable_command_persisted_before_submission_even_when_unavailable() -> None:
    def _handler(request):
        return httpx.Response(503, json={"detail": "no api key configured"})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.status_code == 200
    # The signer was contacted and refused (UNAVAILABLE) -- yet the durable
    # command exists and did NOT advance to an ack.
    assert resp.json()["dispatch_state"] == "UNAVAILABLE"
    intents = h.intents()
    assert len(intents) == 1 and intents[0].idempotency_key == "idem-route-1"
    order = h.order_row()
    assert order.state == OrderState.POLICY_APPROVED.value
    assert order.venue_order_index is None
    assert order.acknowledged_at is None
    assert h.fills() == []


def test_duplicate_idempotency_key_returns_existing_no_second_signer_call() -> None:
    def _handler(request):
        return httpx.Response(200, json={"venue_order_id": "777"})

    h = Harness(_handler)
    first = h.submit()
    second = h.submit()  # same idempotency_key
    assert first.status_code == 200 and second.status_code == 200

    # Exactly ONE signer call total -- the duplicate never dispatched again.
    assert len(h.requests) == 1
    assert second.json()["duplicate"] is True
    assert second.json()["dispatch_state"] is None
    assert first.json()["order_intent_id"] == second.json()["order_intent_id"]
    # And only one durable command exists.
    assert len(h.intents()) == 1


def test_signer_503_facts_unverified_maps_to_blocked_no_ack() -> None:
    def _handler(request):
        return httpx.Response(503, json={"detail": "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.json()["dispatch_state"] == "BLOCKED"
    assert h.order_row().state == OrderState.POLICY_APPROVED.value
    assert h.fills() == []


def test_signer_403_maps_to_denied_no_ack() -> None:
    def _handler(request):
        return httpx.Response(403, json={"detail": "environment must be testnet"})

    h = Harness(_handler)
    resp = h.submit()
    assert resp.json()["dispatch_state"] == "DENIED"
    order = h.order_row()
    assert order.state == OrderState.POLICY_APPROVED.value
    assert order.venue_order_index is None
    assert h.fills() == []


def test_transport_timeout_after_send_maps_to_unknown_requires_reconciliation() -> None:
    def _handler(request):
        raise httpx.ReadTimeout("timed out", request=request)

    h = Harness(_handler)
    resp = h.submit()
    data = resp.json()
    assert data["dispatch_state"] == "UNKNOWN"
    assert data["order_state"] == OrderState.UNKNOWN.value
    assert data["requires_reconciliation"] is True
    # No synthetic venue id / no synthetic fill on the unknown path.
    assert data["venue_order_id_external"] is None
    order = h.order_row()
    assert order.state == OrderState.UNKNOWN.value
    assert order.venue_order_index is None
    assert h.fills() == []


def test_fail_closed_when_signer_unconfigured_disabled_no_network() -> None:
    def _handler(request):  # pragma: no cover - must never be called
        raise AssertionError("unconfigured signer must not be contacted")

    h = Harness(_handler, settings=_Settings(signer_base_url=""))
    resp = h.submit()
    assert resp.status_code == 200
    assert resp.json()["dispatch_state"] == "DISABLED"
    # No network call at all, yet the durable command persisted.
    assert h.requests == []
    assert len(h.intents()) == 1
    assert h.order_row().state == OrderState.POLICY_APPROVED.value


def test_non_testnet_environment_is_rejected_before_any_persist_or_dispatch() -> None:
    def _handler(request):  # pragma: no cover - must never be called
        raise AssertionError("non-testnet must not reach the signer")

    h = Harness(_handler)
    resp = h.submit(environment="mainnet")
    assert resp.status_code == 409
    assert h.requests == []
    assert h.intents() == []
    assert h.order_row() is None


def test_unarmed_mainnet_is_rejected_with_environment_mismatch() -> None:
    # A mainnet request against a testnet-bound (unarmed) deployment is refused by
    # the shared environment gate with a typed ENVIRONMENT_MISMATCH (409) and never
    # reaches the signer or the durable ledger.
    def _handler(request):  # pragma: no cover - must never be called
        raise AssertionError("unarmed mainnet must not reach the signer")

    h = Harness(_handler)
    resp = h.submit(environment="mainnet")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "ENVIRONMENT_MISMATCH"
    assert h.requests == []
    assert h.intents() == []


def test_fully_armed_mainnet_reaches_signer_with_mainnet_body() -> None:
    # A completely-armed production/mainnet deployment IS dispatchable end to end:
    # the route + coordinator gates permit it, the durable command persists, and
    # the signer is contacted with environment='mainnet'. No real network.
    captured: dict = {}

    def _handler(request):
        import json

        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"venue_order_id": "M-1"})

    h = Harness(
        _handler,
        settings=_armed_mainnet_settings(),
        environment="mainnet",
    )
    resp = h.submit(environment="mainnet")
    assert resp.status_code == 200, resp.text
    assert len(h.requests) == 1
    assert captured["body"]["environment"] == "mainnet"
    data = resp.json()
    assert data["dispatch_state"] == "ACKNOWLEDGED"
    assert data["venue_order_id_external"] == "M-1"
    assert h.order_row().state == OrderState.ACKNOWLEDGED.value
