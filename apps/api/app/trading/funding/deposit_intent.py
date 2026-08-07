"""Deposit-intent generation (Plan 4).

Fail closed unless a ``VERIFIED`` registry entry exists. Builds only the closed
approve+deposit calls, binds every required field into an immutable intent, and
is idempotent per ``(agent, subaccount, intent_nonce)``. Creating an intent
never touches risk authority (a deposit only increases available collateral).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.funding import DepositIntent
from app.trading.funding.calldata import (
    DepositAbi,
    FundingCall,
    build_approve_call,
    build_deposit_call,
    calldata_hash,
)
from app.trading.funding.registry import verified_entry


class DepositIntentError(ValueError):
    """Raised for a structurally invalid deposit-intent request."""


@dataclass(frozen=True, slots=True)
class DepositIntentRequest:
    """A closed deposit-intent request. Unknown fields are unrepresentable."""

    live_agent_id: int
    user_id: int
    subaccount_index: int
    environment: str
    chain_id: int
    token_address: str
    user_wallet: str
    amount_base_units: int
    recipient_account_index: int
    intent_nonce: str
    deposit_abi: DepositAbi
    expires_at: datetime

    def __post_init__(self) -> None:
        if isinstance(self.amount_base_units, bool) or not isinstance(self.amount_base_units, int):
            raise DepositIntentError("amount_base_units must be an int (base units)")
        if self.amount_base_units <= 0:
            raise DepositIntentError("amount_base_units must be positive")
        if self.environment not in ("testnet", "mainnet"):
            raise DepositIntentError("environment must be testnet or mainnet")


def _idempotency_key(req: DepositIntentRequest) -> str:
    return f"deposit:{req.environment}:{req.live_agent_id}:{req.subaccount_index}:{req.intent_nonce}"


def build_funding_calls(
    entry, req: DepositIntentRequest
) -> tuple[FundingCall, ...]:
    """Closed approve+deposit calls, bound to the VERIFIED registry entry."""
    approve = build_approve_call(
        token_address=entry.token_address,
        spender=entry.zklighter_address,
        amount_base_units=req.amount_base_units,
    )
    # Deposit args come from the verified ABI descriptor; recipient index and
    # amount are the only values (both uint256). No arbitrary calldata.
    arg_values: tuple[object, ...] = tuple(
        req.recipient_account_index if t == "uint256" and i == 0 else req.amount_base_units
        for i, t in enumerate(req.deposit_abi.arg_types)
    )
    deposit = build_deposit_call(
        zklighter_address=entry.zklighter_address,
        abi=req.deposit_abi,
        arg_values=arg_values,
    )
    return (approve, deposit)


def create_deposit_intent(
    session: Session, req: DepositIntentRequest, *, now: datetime
) -> tuple[DepositIntent, tuple[FundingCall, ...]]:
    """Create (or return the existing idempotent) deposit intent + funding calls."""
    key = _idempotency_key(req)
    existing = session.exec(
        select(DepositIntent).where(DepositIntent.idempotency_key == key)
    ).first()

    entry = verified_entry(
        session,
        environment=req.environment,
        chain_id=req.chain_id,
        token_address=req.token_address,
    )
    if req.deposit_abi.selector != entry.deposit_selector:
        raise DepositIntentError("deposit ABI selector does not match the verified registry")

    calls = build_funding_calls(entry, req)
    if existing is not None:
        return existing, calls  # idempotent: never a second intent for the same nonce

    scale = Decimal(10) ** entry.token_decimals
    human_amount = (Decimal(req.amount_base_units) / scale)

    intent = DepositIntent(
        idempotency_key=key,
        live_agent_id=req.live_agent_id,
        user_id=req.user_id,
        subaccount_index=req.subaccount_index,
        environment=req.environment,
        intent_nonce=req.intent_nonce,
        registry_version=entry.registry_version,
        chain_id=entry.chain_id,
        user_wallet=req.user_wallet,
        token_address=entry.token_address,
        token_decimals=entry.token_decimals,
        amount_base_units=req.amount_base_units,
        amount=human_amount,
        spender=entry.zklighter_address,
        destination_contract=entry.zklighter_address,
        recipient_account_index=req.recipient_account_index,
        method_selector=entry.deposit_selector,
        calldata_hash=calldata_hash(calls),
        expires_at=req.expires_at,
        state="CREATED",
        created_at=now,
        updated_at=now,
    )
    session.add(intent)
    session.commit()
    session.refresh(intent)
    return intent, calls
