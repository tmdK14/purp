"""Deposit settlement & reconciliation orchestration (Plan 4).

A chain receipt alone never settles a deposit: settlement requires the full
twelve-condition check (see :mod:`settlement`) including Lighter collateral
crediting and clean reconciliation. A Lighter balance increase without a
matching intent produces an EXTERNAL_FUNDING reconciliation incident rather than
being silently attributed. Settling a deposit only records external collateral
inflow; it never modifies a mandate, effective-risk authorization, risk ceiling,
position, or high-water mark.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.funding import DepositIntent, DepositReconciliation
from app.trading.models.fees import FeeLedgerEntry
from app.trading.funding.settlement import (
    IntentExpectation,
    ObservedDeposit,
    SettlementCondition,
    first_unmet_condition,
)
from purp_trading_core.fees import ACCOUNTING_RULESET_VERSION
from purp_trading_core.funding_states import DepositState, assert_deposit_transition


@dataclass(frozen=True, slots=True)
class SettlementResult:
    settled: bool
    state: DepositState
    unmet: Optional[SettlementCondition]


def _advance(intent: DepositIntent, target: DepositState, now: datetime) -> None:
    assert_deposit_transition(DepositState(intent.state), target)
    intent.state = target.value
    intent.updated_at = now


# The canonical forward path a deposit walks to settlement. settle_deposit
# advances one valid step at a time from wherever the intent currently is, so
# the persisted state reaches SETTLED only through legal transitions.
_CANONICAL_PATH = (
    DepositState.CREATED, DepositState.AWAITING_WALLET, DepositState.USER_SIGNED,
    DepositState.SUBMITTED, DepositState.CHAIN_CONFIRMED, DepositState.LIGHTER_PENDING,
    DepositState.SETTLED,
)


def _drive_to_settled(intent: DepositIntent, now: datetime) -> bool:
    """Advance the intent step-by-step to SETTLED via legal transitions.

    Returns True iff the intent ends in SETTLED. If the current state is not on
    the canonical forward path (e.g. REORGED/MANUAL_REVIEW/FAILED/EXPIRED), no
    transition is made and False is returned — settlement is refused rather than
    silently asserted.
    """
    current = DepositState(intent.state)
    if current == DepositState.SETTLED:
        return True
    if current not in _CANONICAL_PATH:
        return False
    start = _CANONICAL_PATH.index(current)
    for nxt in _CANONICAL_PATH[start + 1:]:
        _advance(intent, nxt, now)  # each consecutive pair is a legal transition
    return DepositState(intent.state) == DepositState.SETTLED


def settle_deposit(
    session: Session,
    intent: DepositIntent,
    observed: ObservedDeposit,
    *,
    deposit_method_name: str,
    now: datetime,
) -> SettlementResult:
    """Attempt to settle a deposit. Only a fully-verified deposit reaches SETTLED.

    ``deposit_method_name`` is the human method name (e.g. "deposit") the decoded
    calldata must match; the intent stores the selector, the registry the name.
    """
    exp = IntentExpectation(
        chain_id=intent.chain_id,
        user_wallet=intent.user_wallet,
        token_address=intent.token_address,
        amount_base_units=intent.amount_base_units,
        spender=intent.spender,
        destination_contract=intent.destination_contract,
        recipient_account_index=intent.recipient_account_index,
        deposit_method=deposit_method_name,
    )
    unmet = first_unmet_condition(exp, observed)
    if unmet is not None:
        if observed.replaced_or_reorged and DepositState(intent.state) in (
            DepositState.SUBMITTED, DepositState.CHAIN_CONFIRMED,
            DepositState.LIGHTER_PENDING, DepositState.SETTLED,
        ):
            _advance(intent, DepositState.REORGED, now)
        session.add(intent)
        session.add(
            DepositReconciliation(
                environment=intent.environment,
                live_agent_id=intent.live_agent_id,
                subaccount_index=intent.subaccount_index,
                deposit_intent_id=intent.id,
                outcome="PENDING",
                reconciliation_ref=f"deposit:{intent.id}:{unmet.value}",
                detail=f"unmet condition: {unmet.value}",
            )
        )
        session.commit()
        return SettlementResult(settled=False, state=DepositState(intent.state), unmet=unmet)

    # All twelve conditions hold. Idempotency: if this deposit was already
    # settled, do NOT write a second CLEAN reconciliation or a duplicate DEPOSIT
    # cash-flow ledger entry — return the existing settled state unchanged.
    already_settled = (
        DepositState(intent.state) == DepositState.SETTLED
        or session.exec(
            select(DepositReconciliation).where(
                DepositReconciliation.deposit_intent_id == intent.id,
                DepositReconciliation.outcome == "CLEAN",
            )
        ).first()
        is not None
    )
    if already_settled:
        if DepositState(intent.state) != DepositState.SETTLED:
            # A CLEAN reconciliation exists but the state lags: converge it.
            _drive_to_settled(intent, now)
            session.add(intent)
            session.commit()
        return SettlementResult(settled=True, state=DepositState(intent.state), unmet=None)

    # Advance the persisted state to SETTLED through legal transitions only.
    if not _drive_to_settled(intent, now):
        # Not on the canonical path (e.g. REORGED/MANUAL_REVIEW): refuse to
        # settle rather than falsely reporting success.
        session.add(intent)
        session.commit()
        return SettlementResult(
            settled=False, state=DepositState(intent.state), unmet=None
        )

    session.add(intent)
    session.add(
        DepositReconciliation(
            environment=intent.environment,
            live_agent_id=intent.live_agent_id,
            subaccount_index=intent.subaccount_index,
            deposit_intent_id=intent.id,
            lighter_collateral_delta_base_units=intent.amount_base_units,
            outcome="CLEAN",
            reconciliation_ref=f"deposit:{intent.id}:settled",
        )
    )
    # Record ONLY an external cash-flow ledger entry, exactly once. No risk
    # authority changes.
    session.add(
        FeeLedgerEntry(
            environment=intent.environment,
            live_agent_id=intent.live_agent_id,
            subaccount_index=intent.subaccount_index,
            entry_type="DEPOSIT",
            amount=intent.amount,
            is_external_cash_flow=True,
            reconciliation_ref=f"deposit:{intent.id}:settled",
            accounting_ruleset_version=ACCOUNTING_RULESET_VERSION,
            source_ref=f"deposit_intent:{intent.id}",
        )
    )
    session.commit()
    return SettlementResult(settled=True, state=DepositState(intent.state), unmet=None)


def reconcile_external_funding(
    session: Session,
    *,
    environment: str,
    subaccount_index: int,
    live_agent_id: Optional[int],
    delta_base_units: int,
    reconciliation_ref: str,
) -> DepositReconciliation:
    """A Lighter collateral increase with no matching intent: record an
    EXTERNAL_FUNDING incident; never silently attribute it to an agent."""
    incident = DepositReconciliation(
        environment=environment,
        live_agent_id=live_agent_id,
        subaccount_index=subaccount_index,
        lighter_collateral_delta_base_units=delta_base_units,
        outcome="EXTERNAL_FUNDING",
        reconciliation_ref=reconciliation_ref,
        detail="Lighter collateral increase without a matching deposit intent",
    )
    session.add(incident)
    session.commit()
    session.refresh(incident)
    return incident
