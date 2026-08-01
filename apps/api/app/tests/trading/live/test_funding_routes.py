"""Plan 5 funding / creation-fee / refund / withdrawal-readiness routes.

Truthfulness + idempotency guarantees:
- a deposit is never reported settled unless its state is exactly SETTLED;
- tracking sets the tx hash and is idempotent; a conflicting tx is rejected;
- an owed refund is never labelled a completed refund;
- fee settlement alone never makes an agent live-ready;
- cross-agent intent access resolves to AGENT_NOT_FOUND;
- a command without an Idempotency-Key is a 422 VALIDATION_ERROR.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.tests.trading.live._harness import Harness
from app.trading.models.fees import CreationFeeEvent, RefundObligation
from app.trading.models.funding import DepositIntent, DepositReconciliation
from app.v1.live.routes_funding import router

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def h():
    return Harness(router)


def _seed_intent(h, *, live_agent_id, user_id, environment="mainnet",
                 subaccount_index=1, state="CREATED", nonce="n1", tx_hash=None):
    intent = DepositIntent(
        idempotency_key=f"dep:{live_agent_id}:{nonce}",
        live_agent_id=live_agent_id, user_id=user_id,
        subaccount_index=subaccount_index, environment=environment,
        intent_nonce=nonce, registry_version=1, chain_id=42, user_wallet="0xowner",
        token_address="0xtoken", token_decimals=6, amount_base_units=20_000_000,
        amount=Decimal("20"), spender="0xzk", destination_contract="0xzk",
        recipient_account_index=subaccount_index, method_selector="0xdeadbeef",
        calldata_hash="0xhash", expires_at=NOW + timedelta(minutes=30),
        state=state, tx_hash=tx_hash,
    )
    h.session.add(intent)
    h.session.commit()
    h.session.refresh(intent)
    return intent


# --------------------------------------------------------------------------- #
# Deposit status — never settled unless SETTLED
# --------------------------------------------------------------------------- #
def test_deposit_status_never_settled_unless_settled(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="CHAIN_CONFIRMED")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/funding/intents/{intent.id}")
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "CHAIN_CONFIRMED"
    assert body["settled"] is False  # only SETTLED is ever settled


def test_deposit_status_settled_only_when_settled(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="SETTLED")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/funding/intents/{intent.id}")
    assert r.status_code == 200 and r.json()["settled"] is True


def test_list_funding_intents(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    _seed_intent(h, live_agent_id=aid, user_id=uid, nonce="a")
    _seed_intent(h, live_agent_id=aid, user_id=uid, nonce="b")
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/funding/intents")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 2
    assert {row["amount"] for row in rows} == {"20.000000000000000000"}


# --------------------------------------------------------------------------- #
# Track — sets tx_hash, idempotent, conflict rejected
# --------------------------------------------------------------------------- #
def test_track_sets_tx_hash_and_is_idempotent(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="CREATED")
    c = h.client(as_address="0xowner")
    hdr = {"Idempotency-Key": "track-key-123"}
    body = {"tx_hash": "0xabc"}
    r1 = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/track", json=body, headers=hdr)
    r2 = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/track", json=body, headers=hdr)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["tx_hash"] == "0xabc"
    h.session.refresh(intent)
    assert intent.tx_hash == "0xabc"
    # a single chain transaction, not two
    from app.trading.models.funding import ChainTransaction
    from sqlmodel import select
    cts = h.session.exec(select(ChainTransaction)).all()
    assert len(cts) == 1


def test_track_conflicting_tx_hash_is_deposit_conflict(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="SUBMITTED",
                          tx_hash="0xfirst")
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/track",
               json={"tx_hash": "0xsecond"}, headers={"Idempotency-Key": "track-key-999"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "DEPOSIT_CONFLICT"


def test_track_invalid_state_transition(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="SETTLED")
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/track",
               json={"tx_hash": "0xabc"}, headers={"Idempotency-Key": "track-key-777"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "INVALID_STATE_TRANSITION"


def test_track_missing_idempotency_key_is_422(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="CREATED")
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/track",
               json={"tx_hash": "0xabc"})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "VALIDATION_ERROR"


# --------------------------------------------------------------------------- #
# Cancel — CREATED -> EXPIRED
# --------------------------------------------------------------------------- #
def test_cancel_created_becomes_expired(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="CREATED")
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/cancel",
               headers={"Idempotency-Key": "cancel-key-123"})
    assert r.status_code == 200 and r.json()["state"] == "EXPIRED"
    h.session.refresh(intent)
    assert intent.state == "EXPIRED"


def test_cancel_non_created_is_invalid_transition(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    intent = _seed_intent(h, live_agent_id=aid, user_id=uid, state="SUBMITTED")
    c = h.client(as_address="0xowner")
    r = c.post(f"/v1/live/agents/{aid}/funding/intents/{intent.id}/cancel",
               headers={"Idempotency-Key": "cancel-key-456"})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "INVALID_STATE_TRANSITION"


# --------------------------------------------------------------------------- #
# Cross-agent isolation
# --------------------------------------------------------------------------- #
def test_cross_agent_intent_is_agent_not_found(h):
    uid = h.seed_user(address="0xowner")
    aid_a = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                         environment="mainnet", subaccount_index=1)
    aid_b = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                         environment="mainnet", subaccount_index=2)
    # intent belongs to agent A
    intent = _seed_intent(h, live_agent_id=aid_a, user_id=uid, state="CREATED")
    c = h.client(as_address="0xowner")
    # request it under agent B -> must not leak; AGENT_NOT_FOUND
    r = c.get(f"/v1/live/agents/{aid_b}/funding/intents/{intent.id}")
    assert r.status_code == 404
    assert r.json()["detail"]["code"] == "AGENT_NOT_FOUND"


# --------------------------------------------------------------------------- #
# Reconciliation
# --------------------------------------------------------------------------- #
def test_funding_reconciliation_lists_rows(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    h.session.add(DepositReconciliation(
        environment="mainnet", live_agent_id=aid, subaccount_index=1,
        outcome="CLEAN", reconciliation_ref="rec-1", created_at=NOW,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/funding/reconciliation")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1 and rows[0]["outcome"] == "CLEAN"


# --------------------------------------------------------------------------- #
# Creation fee — status + create idempotent
# --------------------------------------------------------------------------- #
def test_creation_fee_status_live_ready_false_and_refund_distinct(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    h.session.add(CreationFeeEvent(
        fee_intent_id="fi-1", environment="mainnet", user_id=uid, live_agent_id=aid,
        step="SETTLEMENT_VERIFIED", amount_base_units=20_000_000, created_at=NOW,
    ))
    # an OWED refund must never be reported as refunded
    h.session.add(RefundObligation(
        obligation_key="ob-1", environment="mainnet", user_id=uid, live_agent_id=aid, fee_intent_id="fi-1",
        amount_base_units=20_000_000, reason="failure", status="REFUND_OWED",
        created_at=NOW, updated_at=NOW,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/creation-fee")
    assert r.status_code == 200
    body = r.json()
    assert body["live_ready"] is False  # fee settlement never implies live-ready
    assert body["amount_base_units"] == 20_000_000
    assert body["latest_step"] == "SETTLEMENT_VERIFIED"
    assert body["refund_owed"] is True
    assert body["refunded"] is False  # owed is not refunded


def test_creation_fee_status_refunded_distinct_from_owed(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    h.session.add(CreationFeeEvent(
        fee_intent_id="fi-2", environment="mainnet", user_id=uid, live_agent_id=aid,
        step="FEE_FINALIZED", amount_base_units=20_000_000, created_at=NOW,
    ))
    h.session.add(RefundObligation(
        obligation_key="ob-2", environment="mainnet", user_id=uid, live_agent_id=aid, fee_intent_id="fi-2",
        amount_base_units=20_000_000, reason="failure", status="REFUNDED",
        refund_tx_hash="0xrefund", created_at=NOW, updated_at=NOW,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/creation-fee")
    body = r.json()
    assert body["refunded"] is True and body["refund_owed"] is False


def test_creation_fee_create_is_idempotent(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    c = h.client(as_address="0xowner")
    hdr = {"Idempotency-Key": "fee-open-123"}
    body = {"fee_intent_id": "fi-create"}
    r1 = c.post(f"/v1/live/agents/{aid}/creation-fee", json=body, headers=hdr)
    r2 = c.post(f"/v1/live/agents/{aid}/creation-fee", json=body, headers=hdr)
    assert r1.status_code == 201 and r2.status_code == 201
    from sqlmodel import select
    events = h.session.exec(
        select(CreationFeeEvent).where(CreationFeeEvent.fee_intent_id == "fi-create")
    ).all()
    assert len(events) == 1  # not double-created


def test_creation_fee_track_advances_step(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    c = h.client(as_address="0xowner")
    c.post(f"/v1/live/agents/{aid}/creation-fee", json={"fee_intent_id": "fi-adv"},
           headers={"Idempotency-Key": "fee-open-adv"})
    r = c.post(f"/v1/live/agents/{aid}/creation-fee/track",
               json={"fee_intent_id": "fi-adv", "step": "USER_AUTHORIZED", "tx_hash": "0xt"},
               headers={"Idempotency-Key": "fee-track-adv"})
    assert r.status_code == 200 and r.json()["latest_step"] == "USER_AUTHORIZED"


# --------------------------------------------------------------------------- #
# Refund obligations — owed not labelled refunded
# --------------------------------------------------------------------------- #
def test_refund_obligations_owed_not_labelled_refunded(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", subaccount_index=1)
    h.session.add(RefundObligation(
        obligation_key="ob-owed", environment="mainnet", user_id=uid, live_agent_id=aid,
        amount_base_units=20_000_000, reason="failure", status="REFUND_OWED",
        created_at=NOW, updated_at=NOW,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/refund-obligations")
    assert r.status_code == 200
    rows = r.json()
    assert len(rows) == 1
    assert rows[0]["status"] == "REFUND_OWED"
    assert rows[0]["refund_tx_hash"] is None  # no completed refund tx


# --------------------------------------------------------------------------- #
# Withdrawal readiness — typed conditions
# --------------------------------------------------------------------------- #
def test_withdrawal_readiness_returns_typed_conditions(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", state="HALTED", subaccount_index=1)
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/withdrawal-readiness")
    assert r.status_code == 200
    body = r.json()
    assert body["ready"] is False  # conservative inputs -> not ready
    codes = {cnd["condition_code"] for cnd in body["conditions"]}
    assert "AGENT_HALTED" in codes and "OWNERSHIP_CORRECT" in codes
    for cnd in body["conditions"]:
        assert set(cnd) == {"condition_code", "ok", "current_value",
                            "required_value", "manual_review"}
    # halted agent -> AGENT_HALTED condition satisfied
    halted = next(x for x in body["conditions"] if x["condition_code"] == "AGENT_HALTED")
    assert halted["ok"] is True


def test_withdrawal_readiness_fee_obligation_triggers_manual_review(h):
    uid = h.seed_user(address="0xowner")
    aid = h.seed_agent(owner_user_id=uid, owner_address="0xowner",
                       environment="mainnet", state="HALTED", subaccount_index=1)
    h.session.add(RefundObligation(
        obligation_key="ob-mr", environment="mainnet", user_id=uid, live_agent_id=aid,
        amount_base_units=20_000_000, reason="failure", status="REFUND_OWED",
        created_at=NOW, updated_at=NOW,
    ))
    h.session.commit()
    c = h.client(as_address="0xowner")
    r = c.get(f"/v1/live/agents/{aid}/withdrawal-readiness")
    body = r.json()
    assert body["requires_manual_review"] is True
    fee = next(x for x in body["conditions"] if x["condition_code"] == "NO_UNRESOLVED_FEE")
    assert fee["manual_review"] is True and fee["ok"] is False
