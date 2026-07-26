"""Ledger-backed paper USDC balances.

The ``paper_balance_entries`` ledger is authoritative; the ``paper_balances``
row is a cached materialization written only in the same transaction that
appends an entry. No endpoint ever accepts a client-supplied balance, and
Redis never sees one.

Every mutation is idempotent on ``(user_id, entry_type, idempotency_key)``:
a duplicate raises ``IDEMPOTENCY_REPLAY`` carrying the original entry id, so
a retried deposit can debit at most once no matter how it races.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ...config import settings
from ..audit import record_audit_event
from ..errors import ErrorCode, V1Error
from ..idempotency import _ensure_sqlite_outer_transaction, is_expected_unique_violation
from ..money import add, neg, q
from ..models import PaperBalance, PaperBalanceEntry


_ENTRY_CONSTRAINT = "uq_paper_balance_entry_idempotency"
_ENTRY_SQLITE_COLUMNS = (
    "paper_balance_entries.user_id",
    "paper_balance_entries.entry_type",
    "paper_balance_entries.idempotency_key",
)

INITIAL_GRANT_KEY = "initial"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_balance(session: Session, user_id: int) -> PaperBalance:
    """The user's balance row, created lazily at zero. Grants nothing."""
    row = session.exec(
        select(PaperBalance).where(PaperBalance.user_id == user_id)
    ).first()
    if row is not None:
        return row
    row = PaperBalance(user_id=user_id, balance=q(Decimal(0)))
    _ensure_sqlite_outer_transaction(session)
    nested = session.begin_nested()
    session.add(row)
    try:
        session.flush()
        nested.commit()
    except IntegrityError as error:
        # Two first reads racing: the loser adopts the winner's row. Only the
        # savepoint rolls back -- the caller's transaction stays intact.
        nested.rollback()
        if not is_expected_unique_violation(
            error,
            constraint="uq_paper_balance_user",
            sqlite_columns=("paper_balances.user_id",),
        ):
            raise
        row = session.exec(
            select(PaperBalance).where(PaperBalance.user_id == user_id)
        ).one()
    return row


def _locked_balance(session: Session, user_id: int) -> PaperBalance:
    get_balance(session, user_id)
    return session.exec(
        select(PaperBalance)
        .where(PaperBalance.user_id == user_id)
        .with_for_update()
    ).one()


def _replay(entry: PaperBalanceEntry) -> V1Error:
    return V1Error(
        409,
        ErrorCode.IDEMPOTENCY_REPLAY,
        "Paper balance mutation already applied",
        {"entry_id": entry.id, "entry_type": entry.entry_type},
    )


def _append(
    session: Session,
    *,
    user_id: int,
    entry_type: str,
    signed_amount: Decimal,
    reference_type: str = "",
    reference_id: int | None = None,
    idempotency_key: str,
    note: str = "",
) -> PaperBalanceEntry:
    """Append one ledger entry and materialize the new balance, atomically."""
    balance = _locked_balance(session, user_id)
    existing = session.exec(
        select(PaperBalanceEntry).where(
            PaperBalanceEntry.user_id == user_id,
            PaperBalanceEntry.entry_type == entry_type,
            PaperBalanceEntry.idempotency_key == idempotency_key,
        )
    ).first()
    if existing is not None:
        raise _replay(existing)

    new_balance = q(add(q(balance.balance), signed_amount))
    if new_balance < 0:
        raise V1Error(
            409,
            ErrorCode.INSUFFICIENT_BALANCE,
            "Insufficient paper balance",
            {"balance": format(q(balance.balance), "f")},
        )

    entry = PaperBalanceEntry(
        user_id=user_id,
        entry_type=entry_type,
        amount=q(signed_amount),
        balance_after=new_balance,
        reference_type=reference_type,
        reference_id=reference_id,
        idempotency_key=idempotency_key,
        note=note,
    )
    _ensure_sqlite_outer_transaction(session)
    nested = session.begin_nested()
    session.add(entry)
    balance.balance = new_balance
    balance.updated_at = _now()
    session.add(balance)
    try:
        session.flush()
        nested.commit()
    except IntegrityError as error:
        nested.rollback()
        if not is_expected_unique_violation(
            error, constraint=_ENTRY_CONSTRAINT, sqlite_columns=_ENTRY_SQLITE_COLUMNS
        ):
            raise
        winner = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.user_id == user_id,
                PaperBalanceEntry.entry_type == entry_type,
                PaperBalanceEntry.idempotency_key == idempotency_key,
            )
        ).one()
        raise _replay(winner) from error
    return entry


def _positive(amount: Decimal) -> Decimal:
    amount = q(amount)
    if amount <= 0:
        raise V1Error(
            409, ErrorCode.VALIDATION_ERROR, "Amount must be a positive decimal"
        )
    return amount


def credit(
    session: Session,
    *,
    user_id: int,
    amount: Decimal,
    entry_type: str,
    reference_type: str = "",
    reference_id: int | None = None,
    idempotency_key: str,
    note: str = "",
) -> PaperBalanceEntry:
    return _append(
        session,
        user_id=user_id,
        entry_type=entry_type,
        signed_amount=_positive(amount),
        reference_type=reference_type,
        reference_id=reference_id,
        idempotency_key=idempotency_key,
        note=note,
    )


def debit(
    session: Session,
    *,
    user_id: int,
    amount: Decimal,
    entry_type: str,
    reference_type: str = "",
    reference_id: int | None = None,
    idempotency_key: str,
    note: str = "",
) -> PaperBalanceEntry:
    return _append(
        session,
        user_id=user_id,
        entry_type=entry_type,
        signed_amount=q(neg(_positive(amount))),
        reference_type=reference_type,
        reference_id=reference_id,
        idempotency_key=idempotency_key,
        note=note,
    )


def ensure_initial_grant(session: Session, user_id: int) -> PaperBalance:
    """Grant the configured starting balance exactly once per user.

    Only while paper deposits are enabled: eligibility is the same gate that
    lets the balance be spent. The grant is idempotent by construction -- the
    ledger key is the constant ``"initial"``.
    """
    from ..feature_flags import FeatureFlag, emergency_flag_state

    # Fail-closed: a resolver failure raises uncaught here too, so the grant
    # is never issued on the strength of a silently-assumed env baseline.
    if not emergency_flag_state(session, FeatureFlag.PAPER_DEPOSITS, config=settings).effective:
        return get_balance(session, user_id)
    try:
        credit(
            session,
            user_id=user_id,
            amount=q(Decimal(settings.v1_paper_initial_balance)),
            entry_type="initial_grant",
            idempotency_key=INITIAL_GRANT_KEY,
            note="initial paper balance grant",
        )
    except V1Error as error:
        if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
            raise
    return get_balance(session, user_id)


def admin_grant(
    session: Session,
    *,
    user_id: int,
    amount: Decimal,
    idempotency_key: str,
    note: str,
    actor: str,
) -> PaperBalanceEntry:
    """Credit paper USDC by admin action, leaving an audit trail."""
    entry = credit(
        session,
        user_id=user_id,
        amount=amount,
        entry_type="admin_grant",
        idempotency_key=idempotency_key,
        note=note,
    )
    record_audit_event(
        session,
        actor_id=actor,
        actor_type="admin",
        action="paper_balance.grant",
        resource_type="paper_balance_entry",
        resource_id=entry.id or 0,
        after={
            "user_id": user_id,
            "amount": format(entry.amount, "f"),
            "balance_after": format(entry.balance_after, "f"),
        },
    )
    return entry
