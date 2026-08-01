"""Plan 4 funding: fail-closed registry, closed call builder, settlement rules."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import app.trading.models  # noqa: F401  registers tables + immutability guard
from app.trading.models.funding import DepositIntent, VerifiedContractRegistry
from app.trading.funding.calldata import (
    DepositAbi,
    FundingCall,
    FundingCallError,
    build_approve_call,
    build_deposit_call,
)
from app.trading.funding.deposit_intent import (
    DepositIntentRequest,
    create_deposit_intent,
)
from app.trading.funding.registry import RegistryUnverified, verified_entry
from app.trading.funding.service import reconcile_external_funding, settle_deposit
from app.trading.funding.settlement import ObservedDeposit

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
TOKEN = "0x5fc5360d0400a0fd4f2af552add042d716f1d168"
ZK = "0x94bab9693ba2f6358507effcbd372b0660afff9d"
WALLET = "0x1111111111111111111111111111111111111111"
DEP_ABI = DepositAbi(method="deposit", selector="0x11223344", arg_types=("uint256", "uint256"))


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _add_verified_entry(session, *, environment="mainnet", chain_id=4663, status="VERIFIED"):
    e = VerifiedContractRegistry(
        environment=environment, registry_version=1, chain_id=chain_id,
        rpc_identifier="rpc", token_symbol="USDG", token_address=TOKEN, token_decimals=6,
        zklighter_address=ZK, deposit_method="deposit", deposit_selector="0x11223344",
        contract_code_hash="0xcode", discovery_source="layer1BasicInfo", evidence_hash="0xev",
        status=status, verified_at=NOW if status == "VERIFIED" else None,
    )
    session.add(e)
    session.commit()
    return e


def _request(**kw) -> DepositIntentRequest:
    base = dict(
        live_agent_id=1, user_id=1, subaccount_index=0, environment="mainnet", chain_id=4663,
        token_address=TOKEN, user_wallet=WALLET, amount_base_units=20_000_000,
        recipient_account_index=0, intent_nonce="n1", deposit_abi=DEP_ABI,
        expires_at=NOW + timedelta(hours=1),
    )
    base.update(kw)
    return DepositIntentRequest(**base)


# --- closed call builder ---------------------------------------------------- #
def test_approve_calldata_is_standard_erc20():
    call = build_approve_call(token_address=TOKEN, spender=ZK, amount_base_units=20_000_000)
    assert call.kind == "approve"
    assert call.selector == "0x095ea7b3"
    # selector + 32-byte spender word + 32-byte amount word = 4 + 64 bytes -> 136 hex chars
    assert len(call.calldata) == 2 + (4 + 32 + 32) * 2


def test_no_arbitrary_call_kind_is_representable():
    with pytest.raises(FundingCallError):
        FundingCall(kind="transfer", to=ZK, selector="0x11111111", calldata="0x")
    with pytest.raises(FundingCallError):
        FundingCall(kind="withdraw", to=ZK, selector="0x11111111", calldata="0x")


def test_deposit_abi_rejects_unknown_arg_types():
    with pytest.raises(FundingCallError):
        DepositAbi(method="deposit", selector="0x11223344", arg_types=("bytes",))


# --- fail-closed registry --------------------------------------------------- #
def test_deposit_intent_fails_closed_without_verified_entry(session):
    _add_verified_entry(session, status="UNVERIFIED")
    with pytest.raises(RegistryUnverified):
        create_deposit_intent(session, _request(), now=NOW)


def test_testnet_unverified_blocks_deposit(session):
    # Testnet entry present but UNVERIFIED (the real testnet blocker): fail closed.
    _add_verified_entry(session, environment="testnet", chain_id=123456, status="UNVERIFIED")
    with pytest.raises(RegistryUnverified):
        create_deposit_intent(
            session,
            _request(environment="testnet", chain_id=123456),
            now=NOW,
        )


# --- intent creation + idempotency ------------------------------------------ #
def test_create_deposit_intent_binds_all_fields_and_is_idempotent(session):
    _add_verified_entry(session)
    intent, calls = create_deposit_intent(session, _request(), now=NOW)
    assert intent.state == "CREATED"
    assert intent.amount == Decimal("20")  # 20_000_000 / 10**6
    assert intent.spender == ZK and intent.destination_contract == ZK
    assert intent.registry_version == 1
    assert calls[0].kind == "approve" and calls[1].kind == "deposit"
    # Idempotent: the same nonce returns the same intent, never a second row.
    again, _ = create_deposit_intent(session, _request(), now=NOW)
    assert again.id == intent.id
    assert len(session.exec(select(DepositIntent)).all()) == 1


# --- settlement: a chain receipt alone is not enough ------------------------ #
def _observed(**kw) -> ObservedDeposit:
    base = dict(
        found=True, chain_id=4663, sender=WALLET, token_address=TOKEN,
        amount_base_units=20_000_000, approve_spender=ZK, deposit_contract=ZK,
        decoded_method="deposit", decoded_recipient_account_index=0, success=True,
        finality_satisfied=True, replaced_or_reorged=False,
        lighter_collateral_credited=True, reconciliation_clean=True,
    )
    base.update(kw)
    return ObservedDeposit(**base)


def test_chain_receipt_without_lighter_credit_is_not_settled(session):
    _add_verified_entry(session)
    intent, _ = create_deposit_intent(session, _request(), now=NOW)
    res = settle_deposit(
        session, intent, _observed(lighter_collateral_credited=False),
        deposit_method_name="deposit", now=NOW,
    )
    assert not res.settled
    assert res.unmet.value == "LIGHTER_COLLATERAL_CREDITED"


def test_wrong_amount_blocks_settlement(session):
    _add_verified_entry(session)
    intent, _ = create_deposit_intent(session, _request(), now=NOW)
    res = settle_deposit(
        session, intent, _observed(amount_base_units=19_000_000),
        deposit_method_name="deposit", now=NOW,
    )
    assert not res.settled and res.unmet.value == "AMOUNT_MATCHES"


def test_full_verification_settles_and_records_external_cash_flow(session):
    from app.trading.models.fees import FeeLedgerEntry
    _add_verified_entry(session)
    intent, _ = create_deposit_intent(session, _request(), now=NOW)
    res = settle_deposit(session, intent, _observed(), deposit_method_name="deposit", now=NOW)
    assert res.settled and res.state.value == "SETTLED"
    # The PERSISTED intent state reached SETTLED via legal transitions.
    session.refresh(intent)
    assert intent.state == "SETTLED"
    ledger = session.exec(select(FeeLedgerEntry)).all()
    assert len(ledger) == 1
    assert ledger[0].entry_type == "DEPOSIT"
    assert ledger[0].is_external_cash_flow is True
    assert ledger[0].amount == Decimal("20")


def test_settlement_is_idempotent_no_double_credit(session):
    # Re-driving settle_deposit (retry / at-least-once worker / reorg re-check)
    # must not duplicate the DEPOSIT cash-flow ledger entry.
    from app.trading.models.fees import FeeLedgerEntry
    from app.trading.models.funding import DepositReconciliation
    _add_verified_entry(session)
    intent, _ = create_deposit_intent(session, _request(), now=NOW)
    for _ in range(3):
        res = settle_deposit(session, intent, _observed(), deposit_method_name="deposit", now=NOW)
        assert res.settled and res.state.value == "SETTLED"
    ledger = session.exec(
        select(FeeLedgerEntry).where(FeeLedgerEntry.entry_type == "DEPOSIT")
    ).all()
    assert len(ledger) == 1  # exactly one 20 USDG credit, not three
    clean = session.exec(
        select(DepositReconciliation).where(DepositReconciliation.outcome == "CLEAN")
    ).all()
    assert len(clean) == 1


def test_lighter_increase_without_intent_is_external_funding_incident(session):
    inc = reconcile_external_funding(
        session, environment="mainnet", subaccount_index=0, live_agent_id=None,
        delta_base_units=5_000_000, reconciliation_ref="ext-1",
    )
    assert inc.outcome == "EXTERNAL_FUNDING"
    assert inc.live_agent_id is None  # never silently attributed
