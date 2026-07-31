"""Archival, read-only accessors for the paper USDC balance ledger.

Paper balances are frozen. The ``paper_balances`` and ``paper_balance_entries``
tables are retained for audit but no longer take any write: the ORM archival
guard (``app.trading.models.immutability``) refuses every insert, update, and
delete of :class:`PaperBalance` / :class:`PaperBalanceEntry`, and the mutating
helpers here refuse before they ever reach the database.

Only reads remain. ``get_balance`` returns the stored balance row if one was
recorded before the freeze, otherwise a transient zero-balance object that is
never added to the session -- so a first read can no longer seed a row.
"""
from __future__ import annotations

from decimal import Decimal

from sqlmodel import Session, select

from ..errors import ErrorCode, V1Error
from ..money import q
from ..models import PaperBalance, PaperBalanceEntry

INITIAL_GRANT_KEY = "initial"


def _archived() -> V1Error:
    return V1Error(
        409,
        ErrorCode.EXECUTION_DISABLED,
        "Paper balances are archived and read-only; no new balance mutations "
        "are accepted while the platform is in its non-trading state.",
    )


def get_balance(session: Session, user_id: int) -> PaperBalance:
    """The user's archived balance row, read-only.

    Returns the stored row if one exists. If none was recorded before the
    freeze, returns a transient zero-balance object that is deliberately NOT
    added to the session -- reads must never create an archived row.
    """
    row = session.exec(
        select(PaperBalance).where(PaperBalance.user_id == user_id)
    ).first()
    if row is not None:
        return row
    return PaperBalance(user_id=user_id, balance=q(Decimal(0)))


def credit(session: Session, **_kwargs: object) -> PaperBalanceEntry:
    """Disabled: paper balances are archived and accept no credits."""
    raise _archived()


def debit(session: Session, **_kwargs: object) -> PaperBalanceEntry:
    """Disabled: paper balances are archived and accept no debits."""
    raise _archived()


def ensure_initial_grant(session: Session, user_id: int) -> PaperBalance:
    """Archival no-op: the initial grant is retired. Returns the read-only row.

    No balance is ever seeded now; callers receive the stored balance (or a
    transient zero) exactly as :func:`get_balance` would return it.
    """
    return get_balance(session, user_id)


def admin_grant(session: Session, **_kwargs: object) -> PaperBalanceEntry:
    """Disabled: administrative paper grants are retired under archival."""
    raise _archived()
