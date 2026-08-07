"""Plan 4 funding / fee / compliance / notification persistence guarantees."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.trading.models.compliance import EligibilityDecision
from app.trading.models.fees import CreationFeeEvent, FeeEvent, FeeLedgerEntry, RealizationEvent
from app.trading.models.funding import DepositIntent, VerifiedContractRegistry
from app.trading.models.immutability import ImmutableRecordError
from app.trading.models.notifications import NotificationEvent

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _deposit_intent(**kw) -> DepositIntent:
    base = dict(
        idempotency_key="idem-1", live_agent_id=1, user_id=1, subaccount_index=0,
        environment="testnet", intent_nonce="n1", registry_version=1, chain_id=46630,
        user_wallet="0xuser", token_address="0xtok", token_decimals=6,
        amount_base_units=20_000_000, amount=Decimal("20"), spender="0xzk",
        destination_contract="0xzk", recipient_account_index=0, method_selector="0xdeadbeef",
        calldata_hash="0xhash", expires_at=NOW,
    )
    base.update(kw)
    return DepositIntent(**base)


def test_deposit_intent_state_is_the_only_mutable_field(session):
    di = _deposit_intent()
    session.add(di)
    session.commit()
    # allowed: lifecycle state + tx_hash
    di.state = "AWAITING_WALLET"
    di.tx_hash = "0xabc"
    session.commit()
    # forbidden: the pinned amount cannot change
    di.amount_base_units = 1
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()


def test_deposit_intent_idempotency_key_unique(session):
    session.add(_deposit_intent(idempotency_key="dup"))
    session.commit()
    session.add(_deposit_intent(idempotency_key="dup", intent_nonce="n2"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_deposit_intent_env_check(session):
    session.add(_deposit_intent(environment="mainnetX"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_creation_fee_amount_is_exactly_20_usdg(session):
    ok = CreationFeeEvent(
        fee_intent_id="fi-1", environment="testnet", user_id=1, step="FEE_INTENT",
        amount_base_units=20_000_000,
    )
    session.add(ok)
    session.commit()
    bad = CreationFeeEvent(
        fee_intent_id="fi-2", environment="testnet", user_id=1, step="FEE_INTENT",
        amount_base_units=19_000_000,
    )
    session.add(bad)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_fee_ledger_entry_is_append_only(session):
    e = FeeLedgerEntry(
        environment="testnet", live_agent_id=1, subaccount_index=0,
        entry_type="REALIZED_PNL", amount=Decimal("5"), accounting_ruleset_version="1.0.0",
    )
    session.add(e)
    session.commit()
    e.amount = Decimal("999")
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()


def test_registry_status_is_mutable_but_addresses_are_not(session):
    r = VerifiedContractRegistry(
        environment="testnet", registry_version=1, chain_id=123456,
        rpc_identifier="rpc-test", token_symbol="USDG",
        token_address="0x581f", token_decimals=6, zklighter_address="0x8413",
        deposit_method="deposit", deposit_selector="0x00000000",
        contract_code_hash="0xcode", discovery_source="layer1BasicInfo",
        evidence_hash="0xev", status="UNVERIFIED",
    )
    session.add(r)
    session.commit()
    r.status = "VERIFIED"  # allowed
    session.commit()
    r.token_address = "0xEVIL"  # forbidden
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()


def test_fee_event_unique_per_realization_and_ruleset(session):
    kw = dict(
        environment="testnet", live_agent_id=1, subaccount_index=0,
        realization_event_id=7, cumulative_performance=Decimal("100"),
        hwm_prev=Decimal("0"), hwm_new=Decimal("100"),
        fee_eligible_profit=Decimal("100"), performance_fee=Decimal("10"),
        accounting_ruleset_version="1.0.0",
    )
    session.add(FeeEvent(**kw))
    session.commit()
    session.add(FeeEvent(**kw))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_eligibility_decision_append_only(session):
    d = EligibilityDecision(
        environment="testnet", user_id=1, state="APPROVED",
        eligibility_policy_version=1, provider="fixture", provider_event_id="ev-1",
    )
    session.add(d)
    session.commit()
    d.state = "REJECTED"
    with pytest.raises(ImmutableRecordError):
        session.commit()
    session.rollback()


def test_notification_event_dedup_unique(session):
    kw = dict(
        environment="testnet", dedup_key="inc1|opened|1|push",
        incident_id="inc1", event_type="opened", material_state_version=1, channel="push",
    )
    session.add(NotificationEvent(**kw))
    session.commit()
    session.add(NotificationEvent(**kw))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
