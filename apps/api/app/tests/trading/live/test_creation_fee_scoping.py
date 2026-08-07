"""Plan 5 blocker 2: creation-fee events are agent-scoped (cross-agent isolation)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
from app.trading.fees.creation_fee import (
    CreationFeeError,
    advance_step,
    open_fee_intent,
)
from app.trading.models.fees import CreationFeeEvent
from app.tests.trading.live._harness import Harness
from app.v1.live.routes_funding import router

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


# --- service-level cross-agent constraints ---------------------------------- #
@pytest.fixture()
def session():
    e = create_engine("sqlite://")
    SQLModel.metadata.create_all(e)
    with Session(e) as s:
        yield s


def test_fee_intent_bound_to_one_agent(session):
    open_fee_intent(session, fee_intent_id="fi", environment="mainnet", user_id=1,
                    live_agent_id=10, now=NOW)
    # Same fee_intent_id for a DIFFERENT agent is rejected.
    with pytest.raises(CreationFeeError):
        advance_step(session, fee_intent_id="fi", environment="mainnet", user_id=1,
                     live_agent_id=99, step="USER_AUTHORIZED", now=NOW)


def test_one_payment_tx_cannot_satisfy_two_agents(session):
    open_fee_intent(session, fee_intent_id="fiA", environment="mainnet", user_id=1,
                    live_agent_id=10, now=NOW)
    advance_step(session, fee_intent_id="fiA", environment="mainnet", user_id=1,
                 live_agent_id=10, step="SETTLEMENT_VERIFIED", now=NOW, tx_hash="0xtx")
    open_fee_intent(session, fee_intent_id="fiB", environment="mainnet", user_id=1,
                    live_agent_id=20, now=NOW)
    with pytest.raises(CreationFeeError):
        advance_step(session, fee_intent_id="fiB", environment="mainnet", user_id=1,
                     live_agent_id=20, step="SETTLEMENT_VERIFIED", now=NOW, tx_hash="0xtx")


def test_duplicate_fee_request_for_same_agent_is_idempotent(session):
    a = open_fee_intent(session, fee_intent_id="fi", environment="mainnet", user_id=1,
                        live_agent_id=10, now=NOW)
    b = open_fee_intent(session, fee_intent_id="fi", environment="mainnet", user_id=1,
                        live_agent_id=10, now=NOW)
    assert a.id == b.id
    assert len(session.exec(select(CreationFeeEvent)).all()) == 1


# --- route-level isolation for two agents of one user ----------------------- #
@pytest.fixture()
def h():
    return Harness(router)


def _two_agents(h):
    uid = h.seed_user(address="0xowner")
    a = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="mainnet", subaccount_index=1)
    b = h.seed_agent(owner_user_id=uid, owner_address="0xowner", environment="mainnet", subaccount_index=2)
    return uid, a, b, h.client(as_address="0xowner")


def test_fee_paid_for_A_does_not_appear_under_B(h):
    uid, a, b, c = _two_agents(h)
    c.post(f"/v1/live/agents/{a}/creation-fee", json={"fee_intent_id": "fi-A"},
           headers={"Idempotency-Key": "feeA-12345"})
    # Agent B has no creation-fee of its own.
    fb = c.get(f"/v1/live/agents/{b}/creation-fee").json()
    assert fb["latest_step"] in ("NONE", "") or fb["fee_intent_id"] == ""
    # Agent A does.
    fa = c.get(f"/v1/live/agents/{a}/creation-fee").json()
    assert fa["fee_intent_id"] == "fi-A"


def test_same_idempotency_key_for_A_and_B_do_not_collide(h):
    uid, a, b, c = _two_agents(h)
    ra = c.post(f"/v1/live/agents/{a}/creation-fee", json={"fee_intent_id": "fi-A"},
                headers={"Idempotency-Key": "shared-key-123"})
    rb = c.post(f"/v1/live/agents/{b}/creation-fee", json={"fee_intent_id": "fi-B"},
                headers={"Idempotency-Key": "shared-key-123"})
    # Same HTTP key but different agent scope -> both succeed independently.
    assert ra.status_code == 201 and rb.status_code == 201
    assert ra.json()["fee_intent_id"] == "fi-A" and rb.json()["fee_intent_id"] == "fi-B"


def test_cross_owner_creation_fee_denied(h):
    uid, a, b, _ = _two_agents(h)
    h.seed_user(address="0xattacker")
    c = h.client(as_address="0xattacker")
    r = c.post(f"/v1/live/agents/{a}/creation-fee", json={"fee_intent_id": "x"},
               headers={"Idempotency-Key": "att-123456"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "AGENT_ACCESS_DENIED"


def test_db_index_blocks_duplicate_payment_tx(session):
    # DB-level guarantee (not just app check): the same (environment, tx_hash)
    # cannot be inserted twice, so one payment tx can never satisfy two agents.
    from sqlalchemy.exc import IntegrityError
    session.add(CreationFeeEvent(
        fee_intent_id="fiA", environment="mainnet", user_id=1, live_agent_id=10,
        step="SETTLEMENT_VERIFIED", amount_base_units=20_000_000, tx_hash="0xsame",
    ))
    session.commit()
    session.add(CreationFeeEvent(
        fee_intent_id="fiB", environment="mainnet", user_id=1, live_agent_id=20,
        step="SETTLEMENT_VERIFIED", amount_base_units=20_000_000, tx_hash="0xsame",
    ))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
