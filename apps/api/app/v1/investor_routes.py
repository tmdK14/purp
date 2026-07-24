"""Investor-facing vault endpoints: quotes, deposits, withdrawals, reads.

Authentication is the wallet session principal. Every state-changing endpoint
requires an ``Idempotency-Key`` and is idempotent under retry and under
concurrent duplicates. Everything here is paper: real money stays disabled.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlmodel import Session, select

from ..database import get_session
from ..services.auth import Principal, require_principal, require_scope
from .errors import ErrorCode, V1Error
from .models import User, Vault, VaultTransaction
from .money import parse_money, q, qs
from .redaction import contains_secret
from .schemas import (
    DepositQuoteOut,
    DepositQuoteRequest,
    DepositRequest,
    VaultTransactionOut,
    WithdrawalQuoteOut,
    WithdrawalQuoteRequest,
    WithdrawalRequest,
)
from .services import get_or_create_user
from .vaults import deposits as deposit_service
from .vaults import withdrawals as withdrawal_service


router = APIRouter(prefix="/v1", tags=["v1-investor"])


def _idempotency_key(
    value: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
) -> str:
    if contains_secret(value):
        raise V1Error(
            422, ErrorCode.VALIDATION_ERROR, "Idempotency key contains secret-shaped data"
        )
    return value


def _vault_or_404(session: Session, vault_id: int) -> Vault:
    vault = session.get(Vault, vault_id)
    if vault is None:
        raise HTTPException(status_code=404, detail="vault not found")
    return vault


def _investor(session: Session, principal: Principal) -> User:
    require_scope(principal, "account:trade")
    return get_or_create_user(session, principal.address)


def _parse_amount(raw: str) -> Decimal:
    try:
        return q(parse_money(raw))
    except ValueError as error:
        raise V1Error(422, ErrorCode.VALIDATION_ERROR, str(error)) from error


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _transaction_out(row: VaultTransaction, *, replayed: bool = False) -> VaultTransactionOut:
    return VaultTransactionOut(
        id=row.id,
        vault_id=row.vault_id,
        transaction_type=row.transaction_type,
        asset=row.asset,
        asset_amount=qs(row.asset_amount),
        share_amount=qs(row.share_amount),
        share_price=qs(row.share_price),
        status=row.status,
        created_at=row.created_at,
        completed_at=row.completed_at,
        replayed=replayed,
    )


@router.post(
    "/vaults/{vault_id}/deposit/quote",
    response_model=DepositQuoteOut,
    summary="Quote a paper deposit",
    description="Validates everything a deposit would validate; changes nothing.",
)
def deposit_quote_endpoint(
    vault_id: int,
    request: DepositQuoteRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    vault = _vault_or_404(session, vault_id)
    user = _investor(session, principal)
    quote = deposit_service.quote_deposit(
        session, vault=vault, user=user, amount=_parse_amount(request.amount), now=_now()
    )
    session.rollback()  # a quote must leave nothing behind, not even a user row flush
    return DepositQuoteOut(
        amount=qs(quote.amount),
        share_price=qs(quote.share_price),
        estimated_shares=qs(quote.estimated_shares),
        performance_fee_bps=quote.performance_fee_bps,
        protocol_fee_share_bps=quote.protocol_fee_share_bps,
        vault_mode=quote.vault_mode,
        quote_expires_at=quote.quote_expires_at,
        risk_acknowledgement=quote.risk_acknowledgement,
    )


@router.post(
    "/vaults/{vault_id}/deposits",
    response_model=VaultTransactionOut,
    status_code=201,
    summary="Deposit paper USDC into a vault",
)
def deposit_endpoint(
    vault_id: int,
    request: DepositRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    from fastapi import Response

    _vault_or_404(session, vault_id)
    user = _investor(session, principal)
    quoted = (
        _parse_amount(request.quoted_share_price)
        if request.quoted_share_price is not None
        else None
    )
    transaction, replayed = deposit_service.execute_deposit(
        session,
        vault_id=vault_id,
        user=user,
        amount=_parse_amount(request.amount),
        idempotency_key=idempotency_key,
        quoted_share_price=quoted,
        now=_now(),
    )
    session.commit()
    session.refresh(transaction)
    body = _transaction_out(transaction, replayed=replayed)
    if replayed:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=200, content=body.model_dump(mode="json"))
    return body


@router.post(
    "/vaults/{vault_id}/withdrawal/quote",
    response_model=WithdrawalQuoteOut,
    summary="Quote a paper withdrawal",
    description="Validates everything a withdrawal would validate; changes nothing.",
)
def withdrawal_quote_endpoint(
    vault_id: int,
    request: WithdrawalQuoteRequest,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    vault = _vault_or_404(session, vault_id)
    user = _investor(session, principal)
    shares = _parse_amount(request.shares) if request.shares is not None else None
    quote = withdrawal_service.quote_withdrawal(
        session,
        vault=vault,
        user=user,
        shares_requested=shares,
        withdraw_all=request.withdraw_all,
        now=_now(),
    )
    session.rollback()
    return WithdrawalQuoteOut(
        shares_to_burn=qs(quote.shares_to_burn),
        share_price=qs(quote.share_price),
        estimated_amount=qs(quote.estimated_amount),
        fee=qs(quote.fee),
        available_liquidity=qs(quote.available_liquidity),
        quote_expires_at=quote.quote_expires_at,
    )


@router.post(
    "/vaults/{vault_id}/withdrawals",
    response_model=VaultTransactionOut,
    status_code=201,
    summary="Withdraw paper USDC from a vault",
)
def withdrawal_endpoint(
    vault_id: int,
    request: WithdrawalRequest,
    principal: Principal = Depends(require_principal),
    idempotency_key: str = Depends(_idempotency_key),
    session: Session = Depends(get_session),
):
    _vault_or_404(session, vault_id)
    user = _investor(session, principal)
    shares = _parse_amount(request.shares) if request.shares is not None else None
    transaction, replayed = withdrawal_service.execute_withdrawal(
        session,
        vault_id=vault_id,
        user=user,
        shares_requested=shares,
        withdraw_all=request.withdraw_all,
        idempotency_key=idempotency_key,
        now=_now(),
    )
    session.commit()
    session.refresh(transaction)
    body = _transaction_out(transaction, replayed=replayed)
    if replayed:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=200, content=body.model_dump(mode="json"))
    return body


