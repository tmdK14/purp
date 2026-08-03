"""Route -> signer -> OFFICIAL SDK end-to-end integration (Plan 6 §5).

Drives the ACTIVE live-execution route with the API ``TestClient`` while the
:class:`SignerDispatchClient`'s httpx client targets the REAL isolated signer
FastAPI app in-process via :class:`httpx.ASGITransport`. The signer is armed
(venue facts verified + submission enabled + a LOCAL throwaway key from
``lighter.signer_client.create_api_key``) and the official ``SignerClient``
sign/submit boundary is spied, so the test proves the FULL chain:

    POST /v1/live/execution/orders
      -> durable OrderIntent + VenueOrder persisted (POLICY_APPROVED, committed)
      -> SignerDispatchClient dispatch (authenticated HTTP)
      -> signer /v1/order (fail-closed gates + fence)
      -> OFFICIAL SignerClient.sign_create_order invoked (chain_id 300, fenced idx)
      -> SDK submit -> typed venue ack
      -> order state -> ACKNOWLEDGED

The official SDK method is asserted to have been actually CALLED (not merely that
the package imports), with the fenced account/api-key/market indices. No byte
leaves the process (ASGI transport + mocked SDK submit); no real venue/key.
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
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
API_KEY_INDEX = 1
MARKET_INDEX = 0
TOKEN = "s3cr3t-internal-token-value"

ETH = MarketMeta(
    market_id=MARKET_INDEX, symbol="ETH", status="active", size_decimals=4,
    price_decimals=2, min_base_amount=Decimal("0.0050"), min_quote_amount=Decimal("10"),
    taker_fee=Decimal("0"), maker_fee=Decimal("0"),
)


# --------------------------------------------------------------------------- #
# Load the REAL isolated signer app by file path (its package name is `app`,
# which collides with the api `app` package, so it is loaded under a unique name).
# --------------------------------------------------------------------------- #
def _load_signer_app():
    root = pathlib.Path(__file__).resolve().parents[5]
    main_path = root / "services" / "purp-lighter-signer" / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("purp_lighter_signer_main", main_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sdk_available() -> bool:
    try:
        from lighter.signer_client import SignerClient, create_api_key  # noqa: F401
        from lighter.endpoint_profiles import ROBINHOOD_TESTNET  # noqa: F401
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _sdk_available(), reason="official lighter-sdk (with native signer) not installed"
)


class _Settings:
    def __init__(self, *, lighter_environment="testnet",
                 signer_base_url="http://signer.internal", signer_internal_token=TOKEN,
                 signer_request_ttl_ms=15000):
        self.lighter_environment = lighter_environment
        self.signer_base_url = signer_base_url
        self.signer_internal_token = SecretStr(signer_internal_token)
        self.signer_request_ttl_ms = signer_request_ttl_ms


def _seed(session: Session) -> None:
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
        venue_account_index=ACCOUNT_INDEX, venue_api_key_index=API_KEY_INDEX,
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


class _SpySDK:
    def __init__(self):
        self.sign_calls: list = []
        self.send_calls: list = []

    def install(self, monkeypatch):
        from lighter.signer_client import SignerClient

        spy = self

        def _sign_create_order(self_client, *args, **kwargs):
            spy.sign_calls.append((self_client, args, dict(kwargs)))
            return ("create-order", '{"MarketIndex": 0}', "0xsignhash", None)

        async def _send_tx(self_client, *, tx_type, tx_info):
            spy.send_calls.append((tx_type, tx_info))

            class _Resp:
                code = 200
                tx_hash = "0xVENUETXHASH"

            return _Resp()

        monkeypatch.setattr(SignerClient, "sign_create_order", _sign_create_order)
        monkeypatch.setattr(SignerClient, "send_tx", _send_tx)


class Harness:
    def __init__(self, signer_app, *, settings: _Settings | None = None):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        _seed(self.session)
        self.settings = settings or _Settings()
        # The signer is reached in-process over ASGI — no real network.
        self.transport = httpx.ASGITransport(app=signer_app)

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

    def submit(self, *, idempotency_key, **over):
        body = {
            "environment": "testnet", "account_index": ACCOUNT_INDEX,
            "api_key_index": API_KEY_INDEX, "market_index": MARKET_INDEX, "market": "ETH",
            "side": "buy", "order_type": "marketable_limit", "size": "0.5000",
            "price": "2005.00", "reduce_only": False, "expiry_ms": 1922000000000,
            "requested_ts": 1722000000000, "nonce": 0,
            "expected_pre_position": "0", "max_post_position": "1.0",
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


@pytest.fixture()
def signer_app():
    return _load_signer_app().app


@pytest.fixture()
def local_key():
    from lighter.signer_client import create_api_key

    priv, _pub, err = create_api_key()
    assert not err, err
    return priv


@pytest.fixture()
def armed_signer(monkeypatch, local_key):
    monkeypatch.setenv("PURP_SIGNER_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("PURP_LIGHTER_VENUE_FACTS_VERIFIED", "true")
    monkeypatch.setenv("PURP_LIGHTER_SUBMISSION_ENABLED", "true")
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", local_key)
    monkeypatch.setenv("PURP_LIGHTER_FENCED_ACCOUNT_INDEX", str(ACCOUNT_INDEX))
    monkeypatch.setenv("PURP_LIGHTER_FENCED_API_KEY_INDEX", str(API_KEY_INDEX))
    monkeypatch.setenv("PURP_LIGHTER_FENCED_MARKET_INDEX", str(MARKET_INDEX))
    monkeypatch.setenv("PURP_LIGHTER_SIZE_DECIMALS", "4")
    monkeypatch.setenv("PURP_LIGHTER_PRICE_DECIMALS", "2")
    return local_key


# --------------------------------------------------------------------------- #
# The end-to-end proof.
# --------------------------------------------------------------------------- #
def test_route_to_signer_to_official_sdk_end_to_end(signer_app, armed_signer, monkeypatch):
    from lighter.endpoint_profiles import ROBINHOOD_TESTNET

    spy = _SpySDK()
    spy.install(monkeypatch)

    h = Harness(signer_app)
    resp = h.submit(idempotency_key="route-sdk-int-1")
    assert resp.status_code == 200, resp.text

    # The OFFICIAL SDK signer method was ACTUALLY invoked (not just importable).
    assert len(spy.sign_calls) == 1, "official sign_create_order was never called"
    self_client, _args, kwargs = spy.sign_calls[0]
    assert self_client.url == ROBINHOOD_TESTNET.api_url
    assert self_client.chain_id == 300
    assert self_client.account_index == ACCOUNT_INDEX
    assert kwargs["market_index"] == MARKET_INDEX
    assert kwargs["api_key_index"] == API_KEY_INDEX
    # ...and the signed tx was submitted through the SDK transport.
    assert len(spy.send_calls) == 1

    # Durable ledger: exactly one OrderIntent + VenueOrder, advanced to ACKNOWLEDGED.
    intents = h.intents()
    assert len(intents) == 1
    assert intents[0].idempotency_key == "route-sdk-int-1"
    order = h.order_row()
    assert order is not None
    assert order.state == OrderState.ACKNOWLEDGED.value

    data = resp.json()
    assert data["dispatch_state"] == "ACKNOWLEDGED"
    assert data["order_state"] == OrderState.ACKNOWLEDGED.value
    # A submission ack carries no numeric venue order index (learned by reconcile);
    # nothing is synthesized and no fill is created.
    assert order.venue_order_index is None
    assert data["venue_order_id_external"] is None
    assert data["requires_reconciliation"] is True
    assert order.cumulative_filled_qty == Decimal("0")
    assert h.fills() == []


def test_duplicate_idempotency_key_no_second_sdk_call(signer_app, armed_signer, monkeypatch):
    spy = _SpySDK()
    spy.install(monkeypatch)

    h = Harness(signer_app)
    first = h.submit(idempotency_key="route-sdk-int-dup")
    second = h.submit(idempotency_key="route-sdk-int-dup")
    assert first.status_code == 200 and second.status_code == 200

    # The official SDK was invoked EXACTLY once despite two identical submits.
    assert len(spy.sign_calls) == 1
    assert second.json()["duplicate"] is True
    assert len(h.intents()) == 1


def test_unarmed_signer_fails_closed_no_sdk_call(signer_app, monkeypatch):
    # Explicitly UNarm the signer (default fail-closed) but keep the token valid.
    monkeypatch.setenv("PURP_SIGNER_INTERNAL_TOKEN", TOKEN)
    monkeypatch.delenv("PURP_LIGHTER_VENUE_FACTS_VERIFIED", raising=False)
    monkeypatch.delenv("PURP_LIGHTER_SUBMISSION_ENABLED", raising=False)
    monkeypatch.delenv("LIGHTER_API_PRIVATE_KEY", raising=False)

    spy = _SpySDK()
    spy.install(monkeypatch)

    h = Harness(signer_app)
    resp = h.submit(idempotency_key="route-sdk-int-unarmed")
    assert resp.status_code == 200
    # Signer returned 503 BLOCKED; the SDK was never invoked and no ack occurred.
    assert resp.json()["dispatch_state"] == "BLOCKED"
    assert spy.sign_calls == []
    order = h.order_row()
    assert order.state == OrderState.POLICY_APPROVED.value
    assert order.venue_order_index is None
    assert h.fills() == []
