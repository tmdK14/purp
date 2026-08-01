"""client_order_index allocation strategy (Plan 2)."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401
from app.tests.trading.execution._support import seed_live_agent
from app.trading.execution.client_order_index import (
    ClientOrderIndexExhausted,
    allocate_client_order_index,
)
from app.trading.models.execution import OrderIntent

_UINT48_MAX = (1 << 48) - 1


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _intent(ctx, coid: int, **over) -> OrderIntent:
    base = dict(
        live_agent_id=ctx.live_agent_id,
        venue_account_index=ctx.venue_account_index,
        strategy_version_id=ctx.strategy_version_id,
        mandate_version_id=ctx.mandate_version_id,
        effective_risk_authorization_id=ctx.effective_risk_authorization_id,
        market="ETH", market_id=0, side="buy", reduce_only=False,
        quantity=Decimal("0.5"), limit_price=Decimal("2000"),
        slippage_bps=Decimal("10"), expected_pre_position=Decimal("0"),
        max_post_position=Decimal("1"), client_order_index=coid,
        order_expiry_ms=1922000000000, idempotency_key=f"i-{coid}",
        correlation_id="c", environment="testnet",
    )
    base.update(over)
    return OrderIntent(**base)


def test_first_allocation_is_one(session):
    ctx = seed_live_agent(session)
    assert allocate_client_order_index(session, venue_account_index=ctx.venue_account_index) == 1


def test_allocation_is_monotonic_per_subaccount(session):
    ctx = seed_live_agent(session)
    session.add(_intent(ctx, 1))
    session.add(_intent(ctx, 2))
    session.commit()
    assert allocate_client_order_index(
        session, venue_account_index=ctx.venue_account_index
    ) == 3


def test_allocation_is_independent_across_subaccounts(session):
    a = seed_live_agent(session, venue_account_index=11, owner="0xa")
    b = seed_live_agent(session, venue_account_index=22, owner="0xb")
    session.add(_intent(a, 5))
    session.commit()
    # b's space is untouched by a's usage.
    assert allocate_client_order_index(session, venue_account_index=22) == 1
    assert allocate_client_order_index(session, venue_account_index=11) == 6
    _ = b  # noqa


def test_exhaustion_raises(session):
    ctx = seed_live_agent(session)
    session.add(_intent(ctx, _UINT48_MAX))
    session.commit()
    with pytest.raises(ClientOrderIndexExhausted):
        allocate_client_order_index(session, venue_account_index=ctx.venue_account_index)
