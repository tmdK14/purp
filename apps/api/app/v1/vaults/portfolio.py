"""Investor portfolio reads: bounded, private, and never another investor's.

Activity reads the paper-balance ledger, which is the single authoritative
record of every paper USDC movement the user has: deposits appear as their
``deposit_debit`` entries, withdrawals as ``withdrawal_credit``, grants as
themselves. One table, one id-descending cursor, no cross-source merge to get
subtly wrong.

**Summary aggregates (A9).** ``portfolio_summary`` folds every
:class:`PortfolioVaultRow` into one set of server-computed totals so the
frontend never has to add up money itself. It reuses exactly the fields
``portfolio_rows`` already computes -- ``total_deposited``,
``total_withdrawn``, ``average_entry_share_price``, ``shares`` and ``value``
-- rather than re-deriving a second accounting basis from raw ledger rows.
The formulas, all exact ``Decimal`` arithmetic, no float anywhere:

    cost_basis_remaining(row) = shares * average_entry_share_price

Weighted-average cost accounting (the model ``deposits.py``/``withdrawals.py``
already implement: a deposit recomputes ``average_entry_share_price`` as the
blended cost of old + new shares; a withdrawal leaves it untouched, since
burning shares at the *current* average cost cannot change the average cost
of what remains) gives an exact identity at every point in a vault's history:
``cost_basis_remaining == total_deposited - (cost basis removed by every
withdrawal so far)``. Turning that around,

    realized_pnl(row) = total_withdrawn - (total_deposited - cost_basis_remaining)
                       = total_withdrawn + cost_basis_remaining - total_deposited

is the *exact* realized gain/loss on every share ever redeemed, derived
purely from the cumulative ledger totals already on the row -- no per-
transaction replay needed, and no dependence on a live share price, so it
stays defined even while a vault is unpriced.

    unrealized_pnl(row) = value - cost_basis_remaining   (row.value is not None)

is the paper gain/loss on shares still held, at the last known NAV.

Portfolio-level, each of the above is simply summed across every row the
investor has ever held a position in (``portfolio_rows`` -- one row per
``VaultAccount``, kept even after a full exit). ``total_deposited`` and
``realized_pnl`` need no live price and are always reported once the investor
has at least one row.

**Unavailable is never zero** (the same rule the public marketplace stats
use, see ``public_routes.py``): if *any currently held* vault (``shares >
0``) is unpriced, a partial sum of only the priced vaults would understate
the truth, so ``current_value``, ``profit``, ``return_fraction`` and
``unrealized_pnl`` all go to ``null`` together rather than silently
excluding the unpriced position. ``unpriced_vault_count`` says why.
``profit = current_value + total_withdrawn - total_deposited`` and always
satisfies ``profit == realized_pnl + unrealized_pnl`` when it is not null --
the two PnL components are a partition of the same total, not a separate
calculation. ``return_fraction = profit / total_deposited`` (``null`` if
``total_deposited`` is zero, which cannot happen for any row that exists,
but is guarded regardless).

If the investor has never held a position in any vault, every monetary field
above is ``null`` (there is nothing to report, which is not the same as
"zero"); ``fees_paid_estimate`` is ``"0.000000000000000000"`` and both counts
are ``0``.

**fees_paid_estimate** attributes each *settled* (or reversed) ``FeeAccrual``
on a vault the investor has a row in, pro-rata by the investor's *current*
share balance against the accrual's own snapshotted ``total_shares`` (the
vault's total shares outstanding at the moment that fee was settled --
performance fees debit vault cash without changing share counts, so this is
the correct denominator). This is exact whenever the investor's holdings in
that vault are unchanged since the settlement, which is the common case; if
shares moved between settlement and now the *current* balance is used as the
best available stand-in. There is no per-investor historical share-balance
ledger to attribute it more exactly, and this module does not add one --
which is why the field is named and documented as an estimate rather than a
promise of retroactive precision. Reversal accruals carry negated amounts, so
an included reversal nets its original settlement back out automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from ..money import add, div, mul, q, q_down, sub
from ..models import (
    FeeAccrual,
    NavSnapshot,
    PaperBalanceEntry,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from . import paper_balances


MAX_PAGE = 100
ZERO = q(Decimal(0))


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


@dataclass(frozen=True)
class PortfolioSummary:
    total_deposited: Decimal | None
    current_value: Decimal | None
    profit: Decimal | None
    return_fraction: Decimal | None
    realized_pnl: Decimal | None
    unrealized_pnl: Decimal | None
    fees_paid_estimate: Decimal
    held_vault_count: int
    unpriced_vault_count: int


def _fees_paid_estimate(session: Session, rows: list[PortfolioVaultRow]) -> Decimal:
    """Pro-rata investor share of every settled/reversed fee on these vaults.

    See the module docstring for the exact attribution rule and its one
    documented approximation (current, not historical, share balance).
    """
    vault_ids = [row.vault_id for row in rows]
    if not vault_ids:
        return ZERO
    accruals = session.exec(
        select(FeeAccrual)
        .where(FeeAccrual.vault_id.in_(vault_ids))  # type: ignore[attr-defined]
        .where(FeeAccrual.status.in_(["settled", "reversal"]))
    ).all()
    shares_by_vault = {row.vault_id: row.shares for row in rows}
    total = ZERO
    for accrual in accruals:
        total_shares = q(accrual.total_shares)
        shares = shares_by_vault.get(accrual.vault_id, ZERO)
        if total_shares <= 0 or shares <= 0:
            continue
        fraction = div(shares, total_shares)
        contribution = q(mul(fraction, q(accrual.gross_performance_fee)))
        total = q(add(total, contribution))
    return total


def portfolio_summary(
    session: Session, user_id: int, rows: list[PortfolioVaultRow]
) -> PortfolioSummary:
    """Server-computed aggregate figures for ``GET /v1/portfolio``.

    ``rows`` must be the output of ``portfolio_rows`` for the same user --
    passed in rather than re-fetched so the endpoint pays for exactly one
    extra bounded query (the fee accruals), never a second per-vault pass.
    """
    if not rows:
        return PortfolioSummary(
            total_deposited=None,
            current_value=None,
            profit=None,
            return_fraction=None,
            realized_pnl=None,
            unrealized_pnl=None,
            fees_paid_estimate=ZERO,
            held_vault_count=0,
            unpriced_vault_count=0,
        )

    held = [row for row in rows if row.shares > 0]
    held_vault_count = len(held)
    unpriced_vault_count = sum(1 for row in held if row.nav_status != "complete")

    total_deposited = ZERO
    total_withdrawn = ZERO
    cost_basis_remaining = ZERO
    realized_pnl = ZERO
    for row in rows:
        total_deposited = q(add(total_deposited, row.total_deposited))
        total_withdrawn = q(add(total_withdrawn, row.total_withdrawn))
        row_cost_basis = q(mul(row.shares, row.average_entry_share_price))
        cost_basis_remaining = q(add(cost_basis_remaining, row_cost_basis))
        row_realized = q(
            sub(q(add(row.total_withdrawn, row_cost_basis)), row.total_deposited)
        )
        realized_pnl = q(add(realized_pnl, row_realized))

    if unpriced_vault_count == 0:
        current_value = ZERO
        for row in rows:
            if row.value is not None:
                current_value = q(add(current_value, row.value))
        unrealized_pnl = q(sub(current_value, cost_basis_remaining))
        profit = q(sub(q(add(current_value, total_withdrawn)), total_deposited))
        return_fraction = (
            q(div(profit, total_deposited)) if total_deposited != 0 else None
        )
    else:
        current_value = None
        unrealized_pnl = None
        profit = None
        return_fraction = None

    fees_paid_estimate = _fees_paid_estimate(session, rows)

    return PortfolioSummary(
        total_deposited=total_deposited,
        current_value=current_value,
        profit=profit,
        return_fraction=return_fraction,
        realized_pnl=realized_pnl,
        unrealized_pnl=unrealized_pnl,
        fees_paid_estimate=fees_paid_estimate,
        held_vault_count=held_vault_count,
        unpriced_vault_count=unpriced_vault_count,
    )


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
