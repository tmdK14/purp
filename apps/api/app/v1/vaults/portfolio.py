"""Investor portfolio reads: bounded, private, and never another investor's.

Activity reads the paper-balance ledger, which is the single authoritative
record of every paper USDC movement the user has: deposits appear as their
``deposit_debit`` entries, withdrawals as ``withdrawal_credit``, grants as
themselves. One table, one id-descending cursor, no cross-source merge to get
subtly wrong.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from ..money import q, q_down, mul
from ..models import (
    NavSnapshot,
    PaperBalanceEntry,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from . import paper_balances


MAX_PAGE = 100


@dataclass(frozen=True)
class PortfolioVaultRow:
    vault_id: int
    vault_name: str
    vault_status: str
    vault_mode: str
    shares: Decimal
    share_price: Decimal | None
    value: Decimal | None
    nav_status: str
    total_deposited: Decimal
    total_withdrawn: Decimal
    average_entry_share_price: Decimal


@dataclass(frozen=True)
class ActivityItem:
    id: int
    kind: str
    amount: Decimal
    balance_after: Decimal
    vault_id: int | None
    transaction_id: int | None
    note: str
    created_at: datetime


def _latest_snapshot_status(session: Session, vault_ids: list[int]) -> dict[int, str]:
    """The status of each vault's most recent snapshot, one bounded query."""
    if not vault_ids:
        return {}
    rows = session.exec(
        select(NavSnapshot.vault_id, NavSnapshot.id, NavSnapshot.status)
        .where(NavSnapshot.vault_id.in_(vault_ids))  # type: ignore[attr-defined]
        .order_by(NavSnapshot.id.desc())
        .limit(MAX_PAGE * 10)
    ).all()
    latest: dict[int, str] = {}
    for vault_id, _snapshot_id, status in rows:
        if vault_id not in latest:
            latest[vault_id] = status
    return latest


def portfolio_rows(session: Session, user_id: int) -> list[PortfolioVaultRow]:
    accounts = session.exec(
        select(VaultAccount)
        .where(VaultAccount.user_id == user_id)
        .order_by(VaultAccount.id)
        .limit(MAX_PAGE)
    ).all()
    if not accounts:
        return []
    vault_ids = [account.vault_id for account in accounts]
    vaults = {
        vault.id: vault
        for vault in session.exec(
            select(Vault).where(Vault.id.in_(vault_ids))  # type: ignore[attr-defined]
        ).all()
    }
    statuses = _latest_snapshot_status(session, vault_ids)

    rows = []
    for account in accounts:
        vault = vaults.get(account.vault_id)
        if vault is None:
            continue
        shares = q(account.share_balance)
        nav_status = statuses.get(vault.id, "complete")
        if nav_status == "complete":
            price = q(vault.share_price)
            value = q_down(mul(shares, price))
        else:
            price = None
            value = None
        rows.append(
            PortfolioVaultRow(
                vault_id=vault.id,
                vault_name=vault.name,
                vault_status=vault.status,
                vault_mode=vault.mode,
                shares=shares,
                share_price=price,
                value=value,
                nav_status=nav_status,
                total_deposited=q(account.total_deposited),
                total_withdrawn=q(account.total_withdrawn),
                average_entry_share_price=q(account.average_entry_share_price),
            )
        )
    return rows


def portfolio_balance(session: Session, user_id: int) -> Decimal:
    return q(paper_balances.get_balance(session, user_id).balance)


_KIND_BY_ENTRY = {
    "initial_grant": "grant",
    "admin_grant": "grant",
    "deposit_debit": "deposit",
    "withdrawal_credit": "withdrawal",
    "adjustment": "adjustment",
}


def activity_page(
    session: Session, user_id: int, *, cursor: int | None, limit: int
) -> tuple[list[ActivityItem], int | None]:
    """One page of ledger activity, newest first; ``cursor`` is the last id seen."""
    limit = max(1, min(limit, MAX_PAGE))
    statement = (
        select(PaperBalanceEntry)
        .where(PaperBalanceEntry.user_id == user_id)
        .order_by(PaperBalanceEntry.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        statement = statement.where(PaperBalanceEntry.id < cursor)
    entries = list(session.exec(statement).all())
    has_more = len(entries) > limit
    entries = entries[:limit]

    transaction_ids = [
        entry.reference_id
        for entry in entries
        if entry.reference_type == "vault_transaction" and entry.reference_id
    ]
    vault_by_transaction: dict[int, int] = {}
    if transaction_ids:
        rows = session.exec(
            select(VaultTransaction.id, VaultTransaction.vault_id).where(
                VaultTransaction.id.in_(transaction_ids)  # type: ignore[attr-defined]
            )
        ).all()
        vault_by_transaction = {row[0]: row[1] for row in rows}

    items = [
        ActivityItem(
            id=entry.id,
            kind=_KIND_BY_ENTRY.get(entry.entry_type, entry.entry_type),
            amount=q(entry.amount),
            balance_after=q(entry.balance_after),
            vault_id=vault_by_transaction.get(entry.reference_id or -1),
            transaction_id=(
                entry.reference_id
                if entry.reference_type == "vault_transaction"
                else None
            ),
            note=entry.note,
            created_at=entry.created_at,
        )
        for entry in entries
    ]
    next_cursor = items[-1].id if has_more and items else None
    return items, next_cursor
