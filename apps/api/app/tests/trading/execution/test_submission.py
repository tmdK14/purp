"""VenueSubmissionGateway: acknowledgement, UNKNOWN, and no-resubmit (Plan 2).

Not production-wired: exercised with a test-only signed payload and a fake
submit client.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
from app.signer.canonical import CanonicalOrderPayload
from app.tests.signer.support import DeterministicTestSigner
from app.tests.trading.execution._support import seed_live_agent
from app.trading.domain.states import InvalidStateTransition, OrderState
from app.trading.execution.preparation import (
    OrderPreparationGateway,
    OrderPreparationRequest,
)
from app.trading.execution.submission import (
    SubmitTransportTimeout,
    VenueSubmissionGateway,
)
from app.trading.models.execution import VenueOrder
from app.venues.lighter.types import MarketMeta

ETH = MarketMeta(
    market_id=0, symbol="ETH", status="active", size_decimals=4, price_decimals=2,
    min_base_amount=Decimal("0.0050"), min_quote_amount=Decimal("10"),
    taker_fee=Decimal("0"), maker_fee=Decimal("0"),
)


class FakeSubmitClient:
    def __init__(self, *, response=None, raises=None) -> None:
        self._response = response
        self._raises = raises
        self.calls = 0

    async def send_tx(self, *, tx_type: int, tx_info: str) -> dict:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        return self._response


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _prepare_and_sign(session) -> tuple[VenueOrder, object]:
    ctx = seed_live_agent(session)
    prepared = OrderPreparationGateway().prepare(
        session,
        OrderPreparationRequest(
            live_agent_id=ctx.live_agent_id,
            venue_account_index=ctx.venue_account_index,
            api_key_index=7,
            strategy_version_id=ctx.strategy_version_id,
            mandate_version_id=ctx.mandate_version_id,
            effective_risk_authorization_id=ctx.effective_risk_authorization_id,
            market="ETH", market_id=0, side="buy", reduce_only=False,
            quantity=Decimal("0.5"), limit_price=Decimal("2005.00"),
            slippage_bps=Decimal("25"), expected_pre_position=Decimal("0"),
            max_post_position=Decimal("1.0"), max_notional=Decimal("5000"),
            order_expiry_ms=1922000000000, nonce=42, environment="testnet",
            idempotency_key="idem-1", correlation_id="corr-1",
        ),
        market_meta=ETH,
    )
    order = session.get(VenueOrder, prepared.venue_order_id)
    # Plan 3 signer would do POLICY_APPROVED -> SIGNED; simulate that here so the
    # not-yet-wired submission gateway can be exercised.
    order.state = OrderState.SIGNED.value
    session.add(order)
    session.flush()
    signed = DeterministicTestSigner().sign_order(prepared.canonical_payload)
    return order, signed


def test_successful_submit_acknowledges(session):
    order, signed = _prepare_and_sign(session)
    gw = VenueSubmissionGateway(
        submit_client=FakeSubmitClient(response={"code": 200, "order_index": 500001})
    )
    outcome = asyncio.run(gw.submit(session, order, signed))
    assert outcome.state is OrderState.ACKNOWLEDGED
    assert order.state == OrderState.ACKNOWLEDGED.value
    assert order.venue_order_index == 500001
    assert order.submitted_at is not None and order.acknowledged_at is not None


def test_timeout_becomes_unknown_without_resubmit(session):
    order, signed = _prepare_and_sign(session)
    client = FakeSubmitClient(raises=SubmitTransportTimeout("timed out"))
    gw = VenueSubmissionGateway(submit_client=client)
    outcome = asyncio.run(gw.submit(session, order, signed))
    assert outcome.state is OrderState.UNKNOWN
    assert order.state == OrderState.UNKNOWN.value
    assert client.calls == 1  # sent exactly once


def test_unknown_order_cannot_be_resubmitted(session):
    order, signed = _prepare_and_sign(session)
    client = FakeSubmitClient(raises=SubmitTransportTimeout("timed out"))
    gw = VenueSubmissionGateway(submit_client=client)
    asyncio.run(gw.submit(session, order, signed))
    # A retry / duplicate queue delivery must not resubmit an UNKNOWN order.
    resubmit_client = FakeSubmitClient(response={"code": 200})
    gw2 = VenueSubmissionGateway(submit_client=resubmit_client)
    with pytest.raises(InvalidStateTransition):
        asyncio.run(gw2.submit(session, order, signed))
    assert resubmit_client.calls == 0
    # client_order_index is unchanged (never regenerated after UNKNOWN).
    assert order.client_order_index == 1


def test_business_rejection_is_terminal(session):
    order, signed = _prepare_and_sign(session)
    gw = VenueSubmissionGateway(
        submit_client=FakeSubmitClient(response={"code": 21120, "message": "invalid signature"})
    )
    outcome = asyncio.run(gw.submit(session, order, signed))
    assert outcome.state is OrderState.REJECTED
    assert order.final_venue_status == 21120


def test_acknowledged_order_cannot_be_resubmitted(session):
    order, signed = _prepare_and_sign(session)
    gw = VenueSubmissionGateway(submit_client=FakeSubmitClient(response={"code": 200}))
    asyncio.run(gw.submit(session, order, signed))
    dup = FakeSubmitClient(response={"code": 200})
    with pytest.raises(InvalidStateTransition):
        asyncio.run(VenueSubmissionGateway(submit_client=dup).submit(session, order, signed))
    assert dup.calls == 0


def test_signed_payload_must_match_order_client_order_index(session):
    order, _ = _prepare_and_sign(session)
    mismatched = DeterministicTestSigner().sign_order(
        CanonicalOrderPayload(
            market_id=0, client_order_index=999999, base_amount_ticks=5000,
            price_ticks=200500, is_ask=False, order_type=0, time_in_force=0,
            reduce_only=False, order_expiry_ms=1922000000000, account_index=11,
            api_key_index=7, nonce=42, integrator_account_index=0,
            integrator_taker_fee=0, integrator_maker_fee=0, correlation_id="c",
        )
    )
    gw = VenueSubmissionGateway(submit_client=FakeSubmitClient(response={"code": 200}))
    with pytest.raises(ValueError):
        asyncio.run(gw.submit(session, order, mismatched))
