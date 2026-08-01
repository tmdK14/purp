"""Plan 4 accounting: realization -> HWM fee events, collection safety, creation fee."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401
from app.trading.models.fees import FeeEvent, FeeLedgerEntry, HwmState, RefundObligation
from app.trading.fees.accounting import RealizationInput, record_realization_and_fee
from app.trading.fees.collection import (
    CollectionSafetyInput,
    evaluate_collection_safety,
    record_collection_attempt,
)
from app.trading.fees.creation_fee import (
    CREATION_FEE_BASE_UNITS,
    fail_after_payment,
    open_fee_intent,
)

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _realization(sid, exit_proceeds, entry_cost=Decimal(0), **kw) -> RealizationInput:
    base = dict(
        environment="mainnet", live_agent_id=1, subaccount_index=0,
        realization_source_id=sid, realized_quantity=Decimal(1),
        position_before=Decimal(1), position_after=Decimal(0),
        entry_cost_basis=entry_cost, exit_proceeds=exit_proceeds,
        funding=Decimal(0), venue_fees=Decimal(0), strategy_version=1,
        mandate_version=1, effective_risk_version=1, reconciliation_ref="rec",
        canonical_input_hash=f"hash-{sid}",
    )
    base.update(kw)
    return RealizationInput(**base)


def test_first_profit_creates_accrued_unpaid_fee_and_advances_hwm(session):
    fe = record_realization_and_fee(session, _realization("r1", Decimal(100)), now=NOW)
    assert fe.performance_fee == Decimal(10)
    assert fe.obligation_state == "ACCRUED_UNPAID"  # never auto-collected
    assert fe.hwm_new == Decimal(100)
    hwm = session.exec(select(HwmState)).all()
    assert len(hwm) == 1 and hwm[0].hwm_value == Decimal(100)


def test_realization_is_idempotent(session):
    a = record_realization_and_fee(session, _realization("r1", Decimal(100)), now=NOW)
    b = record_realization_and_fee(session, _realization("r1", Decimal(100)), now=NOW)
    assert a.id == b.id
    assert len(session.exec(select(FeeEvent)).all()) == 1


def test_deposit_ledger_entry_is_excluded_from_performance(session):
    # A large external deposit must not create fee-eligible profit.
    session.add(
        FeeLedgerEntry(
            environment="mainnet", live_agent_id=1, subaccount_index=0,
            entry_type="DEPOSIT", amount=Decimal(1000), is_external_cash_flow=True,
            accounting_ruleset_version="1.0.0",
        )
    )
    session.commit()
    fe = record_realization_and_fee(session, _realization("r1", Decimal(50)), now=NOW)
    assert fe.cumulative_performance == Decimal(50)  # deposit excluded
    assert fe.performance_fee == Decimal(5)


def test_second_realization_charges_only_incremental_profit(session):
    record_realization_and_fee(session, _realization("r1", Decimal(100)), now=NOW)
    fe2 = record_realization_and_fee(session, _realization("r2", Decimal(50)), now=NOW)
    # cumulative 150, HWM was 100 -> eligible 50 -> fee 5
    assert fe2.cumulative_performance == Decimal(150)
    assert fe2.fee_eligible_profit == Decimal(50)
    assert fe2.performance_fee == Decimal(5)
    assert fe2.hwm_new == Decimal(150)


def test_loss_then_recovery_recovers_before_new_fee(session):
    record_realization_and_fee(session, _realization("r1", Decimal(100)), now=NOW)   # HWM 100
    down = record_realization_and_fee(session, _realization("r2", Decimal(-60)), now=NOW)  # 40
    assert down.performance_fee == Decimal(0) and down.hwm_new == Decimal(100)
    up = record_realization_and_fee(session, _realization("r3", Decimal(90)), now=NOW)  # 130
    assert up.fee_eligible_profit == Decimal(30) and up.performance_fee == Decimal(3)


# --- collection safety (never collects) ------------------------------------- #
def _safety(**kw) -> CollectionSafetyInput:
    base = dict(
        unknown_order_present=False, reconciliation_dirty_or_stale=False,
        emergency_exit_active=False, position_or_balance_uncertain=False,
        margin_buffer_would_break=False, obligation_disputed=False,
        mechanism_authorized=False,
    )
    base.update(kw)
    return CollectionSafetyInput(**base)


def test_unknown_order_blocks_collection():
    d = evaluate_collection_safety(_safety(unknown_order_present=True))
    assert d.outcome == "BLOCKED" and d.reason == "UNKNOWN_ORDER_OUTSTANDING"


def test_dirty_reconciliation_blocks_collection():
    assert evaluate_collection_safety(_safety(reconciliation_dirty_or_stale=True)).outcome == "BLOCKED"


def test_margin_unsafe_defers_collection():
    assert evaluate_collection_safety(_safety(margin_buffer_would_break=True)).outcome == "DEFERRED_UNSAFE"


def test_safe_but_no_mechanism_defers(session):
    d = evaluate_collection_safety(_safety())
    assert d.outcome == "DEFERRED_NO_MECHANISM"
    fe = record_realization_and_fee(session, _realization("r1", Decimal(100)), now=NOW)
    att = record_collection_attempt(session, fee_event=fe, decision=d, now=NOW)
    assert att.attempt_no == 1 and att.outcome == "DEFERRED_NO_MECHANISM"


# --- creation fee ----------------------------------------------------------- #
def test_creation_fee_step_is_idempotent(session):
    a = open_fee_intent(session, fee_intent_id="fi1", environment="mainnet", user_id=1, live_agent_id=1, now=NOW)
    b = open_fee_intent(session, fee_intent_id="fi1", environment="mainnet", user_id=1, live_agent_id=1, now=NOW)
    assert a.id == b.id
    assert a.amount_base_units == CREATION_FEE_BASE_UNITS == 20_000_000


def test_failure_after_payment_without_auto_refund_is_owed_not_refunded(session):
    open_fee_intent(session, fee_intent_id="fi2", environment="mainnet", user_id=1, live_agent_id=1, now=NOW)
    ob = fail_after_payment(
        session, fee_intent_id="fi2", environment="mainnet", user_id=1, live_agent_id=1,
        reason="provisioning_failed", auto_refund_supported=False, now=NOW,
    )
    assert ob.status == "REFUND_OWED"  # never described as a completed refund
    assert ob.refund_tx_hash is None
    # idempotent
    ob2 = fail_after_payment(
        session, fee_intent_id="fi2", environment="mainnet", user_id=1, live_agent_id=1,
        reason="provisioning_failed", auto_refund_supported=False, now=NOW,
    )
    assert ob2.id == ob.id
    assert len(session.exec(select(RefundObligation)).all()) == 1
