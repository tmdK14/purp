"""Developer earnings reads. Simulated in public paper V1: every number here
is a ledger record on ``fee_accruals``; nothing is ever paid out.

``settled`` aggregates settled accruals net of reversals -- a reversal row
carries negated amounts, so a plain sum over both is already net.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from ..money import add, q, sub
from ..models import FeeAccrual, Vault
from .fees import compute_accrual
from .nav import compute_nav


ZERO = q(Decimal(0))

MAX_PAGE = 100


@dataclass(frozen=True)
class EarningsSummary:
    vault_id: int
    gross_vault_profit: Decimal | None
    high_water_mark: Decimal
    current_share_price: Decimal | None
    eligible_profit: Decimal | None
    pending_gross: Decimal | None
    pending_developer: Decimal | None
    pending_protocol: Decimal | None
    settled_gross: Decimal
    settled_developer: Decimal
    settled_protocol: Decimal
    nav_available: bool


def earnings_summary(session: Session, vault: Vault, *, now: datetime) -> EarningsSummary:
    result = compute_nav(session, vault, now=now)

    pending_gross = pending_developer = pending_protocol = None
    eligible = gross_profit = price = None
    if result.available:
        preview = compute_accrual(result, vault)
        pending_gross = preview.gross_fee
        pending_developer = preview.developer_fee
        pending_protocol = preview.protocol_fee
        eligible = preview.eligible_profit
        price = result.share_price
        # Gross vault profit above a 1.00 basis, per share times supply --
        # the simplest honest headline for "what has this vault made".
        gross_profit = q(
            sub(result.net_asset_value, q(result.total_shares))
        ) if q(result.total_shares) > 0 else ZERO

    settled_gross = ZERO
    settled_developer = ZERO
    settled_protocol = ZERO
    rows = session.exec(
        select(FeeAccrual).where(
            FeeAccrual.vault_id == vault.id,
            FeeAccrual.status.in_(("settled", "reversal")),  # type: ignore[attr-defined]
        )
    ).all()
    for row in rows:
        settled_gross = q(add(settled_gross, q(row.gross_performance_fee)))
        settled_developer = q(add(settled_developer, q(row.developer_fee)))
        settled_protocol = q(add(settled_protocol, q(row.protocol_fee)))

    return EarningsSummary(
        vault_id=vault.id,
        gross_vault_profit=gross_profit,
        high_water_mark=q(vault.high_water_mark),
        current_share_price=price,
        eligible_profit=eligible,
        pending_gross=pending_gross,
        pending_developer=pending_developer,
        pending_protocol=pending_protocol,
        settled_gross=settled_gross,
        settled_developer=settled_developer,
        settled_protocol=settled_protocol,
        nav_available=result.available,
    )


def earnings_periods(
    session: Session, vault_id: int, *, cursor: int | None, limit: int
) -> tuple[list[FeeAccrual], int | None]:
    """Cursor-paginated accrual history, newest first, reversals included."""
    limit = max(1, min(limit, MAX_PAGE))
    statement = (
        select(FeeAccrual)
        .where(FeeAccrual.vault_id == vault_id)
        .order_by(FeeAccrual.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        statement = statement.where(FeeAccrual.id < cursor)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = rows[-1].id if has_more and rows else None
    return rows, next_cursor
