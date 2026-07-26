"""Investor-facing vault endpoints: quotes, deposits, withdrawals, reads.

Authentication is the wallet session principal. Every state-changing endpoint
requires an ``Idempotency-Key`` and is idempotent under retry and under
concurrent duplicates. Everything here is paper: real money stays disabled.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from sqlmodel import Session, select

from ..database import get_session
from ..services.auth import Principal, require_principal, require_scope
from .errors import ErrorCode, V1Error
from .models import User, Vault, VaultTransaction
from .money import parse_money, q, qs
from .redaction import contains_secret
from .schemas import (
    ActivityItemOut,
    ActivityPageOut,
    DepositQuoteOut,
    DepositQuoteRequest,
    DepositRequest,
    NavPointOut,
    NavSeriesOut,
    PortfolioOut,
    PortfolioSummaryOut,
    PortfolioVaultDetailOut,
    PortfolioVaultRowOut,
    PublicVaultOut,
    VaultPerformanceOut,
    VaultTransactionOut,
    WithdrawalQuoteOut,
    WithdrawalQuoteRequest,
    WithdrawalRequest,
)
from .services import get_or_create_user
from .vaults import deposits as deposit_service
from .vaults import portfolio as portfolio_service
from .vaults import returns as returns_service
from .vaults import withdrawals as withdrawal_service
from .vaults.public_projection import public_vault_out as _public_vault_out


router = APIRouter(prefix="/v1", tags=["v1-investor"])


def _idempotency_key(
    value: str = Header(alias="Idempotency-Key", min_length=8, max_length=128),
) -> str:
    if contains_secret(value):
        raise V1Error(
            422, ErrorCode.VALIDATION_ERROR, "Idempotency key contains secret-shaped data"
        )
    from .vaults.system_keys import is_system_key

    if is_system_key(value):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Idempotency keys beginning with 'sys:' are reserved for the platform",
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




def _portfolio_row_out(row) -> PortfolioVaultRowOut:
    return PortfolioVaultRowOut(
        vault_id=row.vault_id,
        vault_name=row.vault_name,
        vault_status=row.vault_status,
        vault_mode=row.vault_mode,
        shares=qs(row.shares),
        share_price=qs(row.share_price) if row.share_price is not None else None,
        value=qs(row.value) if row.value is not None else None,
        nav_status=row.nav_status,
        total_deposited=qs(row.total_deposited),
        total_withdrawn=qs(row.total_withdrawn),
        average_entry_share_price=qs(row.average_entry_share_price),
    )


@router.get(
    "/portfolio",
    response_model=PortfolioOut,
    summary="Read the caller's paper portfolio",
)
def portfolio_endpoint(
    response: Response,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    user = get_or_create_user(session, principal.address)
    rows = portfolio_service.portfolio_rows(session, user.id)
    balance = portfolio_service.portfolio_balance(session, user.id)
    summary = portfolio_service.portfolio_summary(session, user.id, rows)
    session.commit()
    # An authenticated balance must never be served from a shared cache.
    response.headers["Cache-Control"] = "private, no-store"
    return PortfolioOut(
        paper_balance=qs(balance),
        vaults=[_portfolio_row_out(row) for row in rows],
        summary=PortfolioSummaryOut(
            total_deposited=(
                qs(summary.total_deposited)
                if summary.total_deposited is not None
                else None
            ),
            current_value=(
                qs(summary.current_value) if summary.current_value is not None else None
            ),
            profit=qs(summary.profit) if summary.profit is not None else None,
            return_fraction=(
                qs(summary.return_fraction)
                if summary.return_fraction is not None
                else None
            ),
            realized_pnl=(
                qs(summary.realized_pnl) if summary.realized_pnl is not None else None
            ),
            unrealized_pnl=(
                qs(summary.unrealized_pnl)
                if summary.unrealized_pnl is not None
                else None
            ),
            fees_paid_estimate=qs(summary.fees_paid_estimate),
            held_vault_count=summary.held_vault_count,
            unpriced_vault_count=summary.unpriced_vault_count,
        ),
    )


@router.get(
    "/portfolio/activity",
    response_model=ActivityPageOut,
    summary="Read the caller's paper-ledger activity",
)
def portfolio_activity_endpoint(
    response: Response,
    cursor: int | None = Query(default=None, ge=1),
    limit: int = Query(default=25, ge=1, le=100),
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    user = get_or_create_user(session, principal.address)
    items, next_cursor = portfolio_service.activity_page(
        session, user.id, cursor=cursor, limit=limit
    )
    session.commit()
    response.headers["Cache-Control"] = "private, no-store"
    return ActivityPageOut(
        items=[
            ActivityItemOut(
                id=item.id,
                kind=item.kind,
                amount=qs(item.amount),
                balance_after=qs(item.balance_after),
                vault_id=item.vault_id,
                transaction_id=item.transaction_id,
                note=item.note,
                created_at=item.created_at,
            )
            for item in items
        ],
        next_cursor=next_cursor,
    )


@router.get(
    "/portfolio/vaults/{vault_id}",
    response_model=PortfolioVaultDetailOut,
    summary="Read the caller's position in one vault",
)
def portfolio_vault_endpoint(
    response: Response,
    vault_id: int,
    principal: Principal = Depends(require_principal),
    session: Session = Depends(get_session),
):
    require_scope(principal, "account:read")
    user = get_or_create_user(session, principal.address)
    vault = _vault_or_404(session, vault_id)
    rows = [
        row
        for row in portfolio_service.portfolio_rows(session, user.id)
        if row.vault_id == vault_id
    ]
    session.commit()
    if not rows:
        raise HTTPException(status_code=404, detail="no position in this vault")
    response.headers["Cache-Control"] = "private, no-store"
    return PortfolioVaultDetailOut(
        account=_portfolio_row_out(rows[0]),
        vault=_public_vault_out(vault),
    )


@router.get(
    "/vaults/{vault_id}/performance",
    response_model=VaultPerformanceOut,
    summary="Read a vault's performance metrics",
)
def vault_performance_endpoint(
    response: Response,
    vault_id: int,
    session: Session = Depends(get_session),
):
    vault = _vault_or_404(session, vault_id)
    perf = returns_service.compute_performance(session, vault, now=_now())
    response.headers["Cache-Control"] = "public, max-age=30"

    def _opt(value):
        return qs(value) if value is not None else None

    return VaultPerformanceOut(
        return_24h=_opt(perf.return_24h),
        return_7d=_opt(perf.return_7d),
        return_30d=_opt(perf.return_30d),
        return_all_time=_opt(perf.return_all_time),
        current_drawdown=_opt(perf.current_drawdown),
        max_drawdown=_opt(perf.max_drawdown),
        volatility=_opt(perf.volatility),
        best_day=_opt(perf.best_day),
        worst_day=_opt(perf.worst_day),
        win_rate=_opt(perf.win_rate),
        profit_factor=_opt(perf.profit_factor),
        average_leverage=_opt(perf.average_leverage),
        peak_leverage=_opt(perf.peak_leverage),
        trade_count=perf.trade_count,
        vault_age_seconds=perf.vault_age_seconds,
        calculation_version=perf.calculation_version,
    )


_NAV_SERIES_CAP = 500


@router.get(
    "/vaults/{vault_id}/nav",
    response_model=NavSeriesOut,
    summary="Read a vault's NAV series",
    description=(
        "Downsampled to the last snapshot per interval bucket, capped at 500 "
        "points per response. Never the unlimited history."
    ),
)
def vault_nav_series_endpoint(
    response: Response,
    vault_id: int,
    interval: str = Query(default="day", pattern="^(raw|hour|day)$"),
    from_: datetime | None = Query(default=None, alias="from"),
    to: datetime | None = Query(default=None),
    session: Session = Depends(get_session),
):
    from .models import NavSnapshot

    _vault_or_404(session, vault_id)
    statement = (
        select(NavSnapshot)
        .where(NavSnapshot.vault_id == vault_id)
        .order_by(NavSnapshot.id.desc())
        .limit(_NAV_SERIES_CAP * 4)
    )
    if from_ is not None:
        statement = statement.where(NavSnapshot.timestamp >= from_)
    if to is not None:
        statement = statement.where(NavSnapshot.timestamp <= to)
    rows = list(reversed(session.exec(statement).all()))

    if interval == "raw":
        sampled = rows[-_NAV_SERIES_CAP:]
    else:
        fmt = "%Y-%m-%dT%H" if interval == "hour" else "%Y-%m-%d"
        buckets: dict[str, NavSnapshot] = {}
        for row in rows:
            buckets[row.timestamp.strftime(fmt)] = row
        sampled = [buckets[key] for key in sorted(buckets)][-_NAV_SERIES_CAP:]

    response.headers["Cache-Control"] = "public, max-age=30"
    return NavSeriesOut(
        vault_id=vault_id,
        interval=interval,
        points=[
            NavPointOut(
                timestamp=row.timestamp,
                share_price=qs(row.share_price),
                net_assets=qs(row.net_assets),
                status=row.status,
            )
            for row in sampled
        ],
    )
