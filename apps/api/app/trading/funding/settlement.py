"""Deposit settlement verification (Plan 4). Pure; a chain receipt alone is
never sufficient.

A deposit is SETTLED only when ALL twelve conditions hold. This module verifies
the locally-checkable subset against the intent and the verified registry, and
combines it with the externally-supplied finality / Lighter-credit /
reconciliation signals. It returns the specific first failing condition so a
withdrawal-readiness-style typed reason is always available.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Optional


class SettlementCondition(StrEnum):
    TX_FOUND = "TX_FOUND"
    CHAIN_ID_MATCHES = "CHAIN_ID_MATCHES"
    SENDER_MATCHES = "SENDER_MATCHES"
    TOKEN_MATCHES = "TOKEN_MATCHES"
    AMOUNT_MATCHES = "AMOUNT_MATCHES"
    APPROVE_DEPOSIT_CONTRACTS_MATCH = "APPROVE_DEPOSIT_CONTRACTS_MATCH"
    CALLDATA_DECODES = "CALLDATA_DECODES"
    TX_SUCCEEDED = "TX_SUCCEEDED"
    FINALITY_SATISFIED = "FINALITY_SATISFIED"
    NOT_REPLACED_OR_REORGED = "NOT_REPLACED_OR_REORGED"
    LIGHTER_COLLATERAL_CREDITED = "LIGHTER_COLLATERAL_CREDITED"
    RECONCILIATION_CLEAN = "RECONCILIATION_CLEAN"


@dataclass(frozen=True, slots=True)
class IntentExpectation:
    """The intent's binding fields the transaction must match exactly."""

    chain_id: int
    user_wallet: str
    token_address: str
    amount_base_units: int
    spender: str
    destination_contract: str
    recipient_account_index: int
    deposit_method: str


@dataclass(frozen=True, slots=True)
class ObservedDeposit:
    """Independently decoded on-chain facts + external settlement signals."""

    found: bool
    chain_id: Optional[int]
    sender: Optional[str]
    token_address: Optional[str]
    amount_base_units: Optional[int]
    approve_spender: Optional[str]
    deposit_contract: Optional[str]
    decoded_method: Optional[str]
    decoded_recipient_account_index: Optional[int]
    success: bool
    finality_satisfied: bool
    replaced_or_reorged: bool
    lighter_collateral_credited: bool
    reconciliation_clean: bool


def _eq_addr(a: Optional[str], b: Optional[str]) -> bool:
    return a is not None and b is not None and a.lower() == b.lower()


def first_unmet_condition(
    intent: IntentExpectation, obs: ObservedDeposit
) -> Optional[SettlementCondition]:
    """Return the first unmet settlement condition, or ``None`` if all hold."""
    C = SettlementCondition
    if not obs.found:
        return C.TX_FOUND
    if obs.chain_id != intent.chain_id:
        return C.CHAIN_ID_MATCHES
    if not _eq_addr(obs.sender, intent.user_wallet):
        return C.SENDER_MATCHES
    if not _eq_addr(obs.token_address, intent.token_address):
        return C.TOKEN_MATCHES
    if obs.amount_base_units != intent.amount_base_units:
        return C.AMOUNT_MATCHES
    if not (
        _eq_addr(obs.approve_spender, intent.spender)
        and _eq_addr(obs.deposit_contract, intent.destination_contract)
    ):
        return C.APPROVE_DEPOSIT_CONTRACTS_MATCH
    if (
        obs.decoded_method != intent.deposit_method
        or obs.decoded_recipient_account_index != intent.recipient_account_index
    ):
        return C.CALLDATA_DECODES
    if not obs.success:
        return C.TX_SUCCEEDED
    if not obs.finality_satisfied:
        return C.FINALITY_SATISFIED
    if obs.replaced_or_reorged:
        return C.NOT_REPLACED_OR_REORGED
    if not obs.lighter_collateral_credited:
        return C.LIGHTER_COLLATERAL_CREDITED
    if not obs.reconciliation_clean:
        return C.RECONCILIATION_CLEAN
    return None


def is_settled(intent: IntentExpectation, obs: ObservedDeposit) -> bool:
    return first_unmet_condition(intent, obs) is None
