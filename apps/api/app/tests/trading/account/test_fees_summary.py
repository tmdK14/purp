"""Plan 7 Phase 4 — fees/accounting SUMMARY (read-only; no collection).

The endpoint aggregates existing ``FeeEvent`` / ``HwmState`` / ``RefundObligation``
rows for an owner's agent. It performs no collection (``collection_enabled`` is
always False) and is owner-scoped through the shared authorization service.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.tests.trading.live._harness import Harness
from app.trading.models.fees import FeeEvent, HwmState, RefundObligation
from app.v1.live.routes_account import router

OWNER = "0xowner"
OTHER = "0xstranger"


def _fee_event(
    *, live_agent_id: int, realization_event_id: int, fee: Decimal, state: str,
    env: str = "mainnet",
) -> FeeEvent:
    return FeeEvent(
        environment=env,
        live_agent_id=live_agent_id,
        subaccount_index=0,
        realization_event_id=realization_event_id,
        cumulative_performance=Decimal("0"),
        hwm_prev=Decimal("0"),
        hwm_new=Decimal("0"),
        fee_eligible_profit=Decimal("0"),
        performance_fee=fee,
        accounting_ruleset_version="v1",
        obligation_state=state,
    )


def _seed(h: Harness, aid: int) -> None:
    # Two accrued-unpaid fees (3 + 4 = 7) and one settled fee (5).
    h.session.add(_fee_event(live_agent_id=aid, realization_event_id=1,
                             fee=Decimal("3"), state="ACCRUED_UNPAID"))
    h.session.add(_fee_event(live_agent_id=aid, realization_event_id=2,
                             fee=Decimal("4"), state="ACCRUED_UNPAID"))
    h.session.add(_fee_event(live_agent_id=aid, realization_event_id=3,
                             fee=Decimal("5"), state="SETTLED"))
    # Two HWM versions; the latest (v2) must win.
    h.session.add(HwmState(
        environment="mainnet", live_agent_id=aid, subaccount_index=0,
        hwm_version=1, hwm_value=Decimal("100"),
        cumulative_performance=Decimal("10"), accounting_ruleset_version="v1",
    ))
    h.session.add(HwmState(
        environment="mainnet", live_agent_id=aid, subaccount_index=0,
        hwm_version=2, hwm_value=Decimal("250"),
        cumulative_performance=Decimal("40"), accounting_ruleset_version="v1",
    ))
    # One refund owed.
    h.session.add(RefundObligation(
        obligation_key=f"ob-{aid}", environment="mainnet", user_id=1,
        live_agent_id=aid, amount_base_units=20_000_000, reason="test",
        status="REFUND_OWED",
    ))
    h.session.commit()


def test_fees_summary_aggregates_correctly():
    h = Harness(router)
    uid = h.seed_user(address=OWNER)
    aid = h.seed_agent(owner_user_id=uid, owner_address=OWNER)
    _seed(h, aid)

    r = h.client(as_address=OWNER).get(f"/v1/live/agents/{aid}/fees/summary")
    assert r.status_code == 200, r.text
    body = r.json()

    assert Decimal(body["accrued_performance_fee"]) == Decimal("7")
    assert Decimal(body["settled_performance_fee"]) == Decimal("5")
    assert body["fee_event_count"] == 3
    assert Decimal(body["hwm_value"]) == Decimal("250")
    assert body["hwm_version"] == 2
    assert Decimal(body["cumulative_performance"]) == Decimal("40")
    assert body["refund_owed_count"] == 1
    assert body["collection_enabled"] is False
    assert body["environment"] == "mainnet"


def test_fees_summary_empty_agent_reports_zeros():
    h = Harness(router)
    uid = h.seed_user(address=OWNER)
    aid = h.seed_agent(owner_user_id=uid, owner_address=OWNER)

    r = h.client(as_address=OWNER).get(f"/v1/live/agents/{aid}/fees/summary")
    assert r.status_code == 200, r.text
    body = r.json()
    assert Decimal(body["accrued_performance_fee"]) == Decimal("0")
    assert Decimal(body["settled_performance_fee"]) == Decimal("0")
    assert body["fee_event_count"] == 0
    assert body["hwm_value"] is None
    assert body["hwm_version"] is None
    assert body["refund_owed_count"] == 0
    assert body["collection_enabled"] is False


def test_fees_summary_cross_owner_is_denied():
    h = Harness(router)
    owner_uid = h.seed_user(address=OWNER)
    aid = h.seed_agent(owner_user_id=owner_uid, owner_address=OWNER)
    _seed(h, aid)
    # A different authenticated wallet (with its own user row) is not the owner.
    h.seed_user(address=OTHER)

    r = h.client(as_address=OTHER).get(f"/v1/live/agents/{aid}/fees/summary")
    assert r.status_code in (403, 404), r.text
