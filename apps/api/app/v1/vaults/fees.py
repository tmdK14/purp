"""The high-water-mark performance fee engine.

Fees are computed per settlement period, never per trade. The high-water mark
is a per-share price on the vault row. Because the *accrued* fee is already
deducted inside NAV (see ``nav.py``), settlement converts accrual into a cash
debit plus earnings records **without moving the share price at all** -- the
``fee_settlement_before`` and ``fee_settlement_after`` snapshots must carry
identical prices, and the invariant checker enforces exactly that.

Earnings stay simulated: developer and protocol amounts live on the
``fee_accruals`` ledger and are never credited to any paper USDC balance in
public paper V1.

Reversal is a compensating pair, never an edit: a ``status='reversal'`` row
with negated amounts pointing at the settled original, a compensating
``performance_fee_reversal`` vault transaction crediting cash back, and the
high-water mark restored to the reversed period's starting value.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ...config import settings
from ..audit import record_audit_event
from ..errors import ErrorCode, V1Error
from ..idempotency import _ensure_sqlite_outer_transaction, is_expected_unique_violation
from ..money import add, div, mul, neg, q, q_down, sub
from ..models import FeeAccrual, Vault, VaultTransaction
from ..observability.metrics import FEE_FAILURES_TOTAL
from .nav import NavResult, compute_nav, record_snapshot, require_available
from .shares import share_price as _share_price
from .system_keys import fee_reversal_key, fee_settlement_key


ZERO = q(Decimal(0))

_TXN_CONSTRAINT = "uq_vault_transaction_idempotency"
_TXN_SQLITE_COLUMNS = (
    "vault_transactions.vault_id",
    "vault_transactions.user_id",
    "vault_transactions.idempotency_key",
)


def _guarded_system_insert(session: Session, transaction: VaultTransaction) -> None:
    """Flush one system transaction inside a savepoint.

    A collision on the idempotency index — however it arose — must surface as
    a typed conflict, never an unhandled 500, and must roll back only the
    savepoint, leaving the caller's outer transaction intact.
    """
    _ensure_sqlite_outer_transaction(session)
    nested = session.begin_nested()
    session.add(transaction)
    try:
        session.flush()
        nested.commit()
    except IntegrityError as error:
        nested.rollback()
        if not is_expected_unique_violation(
            error, constraint=_TXN_CONSTRAINT, sqlite_columns=_TXN_SQLITE_COLUMNS
        ):
            raise
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "System transaction key is already claimed",
            {"idempotency_key": transaction.idempotency_key},
        ) from error


@dataclass(frozen=True)
class AccrualPreview:
    """The fee arithmetic for one moment, before anything is written."""

    pre_fee_share_price: Decimal
    high_water_mark: Decimal
    eligible_per_share: Decimal
    eligible_profit: Decimal
    gross_fee: Decimal
    developer_fee: Decimal
    protocol_fee: Decimal
    total_shares: Decimal


def compute_accrual(result: NavResult, vault: Vault) -> AccrualPreview:
    """Pure fee arithmetic from an available NAV result.

    gross is rounded down; the developer share is rounded down; the protocol
    share is ``gross - developer`` by subtraction, never independently
    rounded, so the split reconciles exactly, always.
    """
    total_shares = q(result.total_shares)
    hwm = q(vault.high_water_mark)
    pre_fee_price = (
        _share_price(result.nav_pre_fee, total_shares) if result.available else ZERO
    )
    eligible_per_share = q(sub(pre_fee_price, hwm))
    if eligible_per_share < 0 or total_shares == 0 or vault.performance_fee_bps <= 0:
        eligible_per_share = ZERO
    eligible_profit = q(mul(eligible_per_share, total_shares))
    gross = q_down(
        div(mul(eligible_profit, Decimal(vault.performance_fee_bps)), Decimal(10000))
    )
    developer = q_down(
        div(
            mul(gross, Decimal(10000 - vault.protocol_fee_share_bps)),
            Decimal(10000),
        )
    )
    protocol = q(sub(gross, developer))
    return AccrualPreview(
        pre_fee_share_price=pre_fee_price,
        high_water_mark=hwm,
        eligible_per_share=eligible_per_share,
        eligible_profit=eligible_profit,
        gross_fee=gross,
        developer_fee=developer,
        protocol_fee=protocol,
        total_shares=total_shares,
    )


def validate_fee_config(
    vault: Vault, *, performance_fee_bps: int, protocol_fee_share_bps: int
) -> None:
    """Range-check a fee configuration and forbid retroactive changes."""
    if not 0 <= performance_fee_bps <= settings.v1_max_performance_fee_bps:
        raise V1Error(
            409,
            ErrorCode.VALIDATION_ERROR,
            "Performance fee is outside the allowed range",
            {"max_performance_fee_bps": settings.v1_max_performance_fee_bps},
        )
    if not 0 <= protocol_fee_share_bps <= 10000:
        raise V1Error(
            409, ErrorCode.VALIDATION_ERROR, "Protocol fee share must be 0..10000 bps"
        )
    changed = (
        performance_fee_bps != vault.performance_fee_bps
        or protocol_fee_share_bps != vault.protocol_fee_share_bps
    )
    if changed and q(vault.total_shares) > 0:
        raise V1Error(
            409,
            ErrorCode.FEE_LOCKED,
            "Fee terms cannot change while investors hold shares",
            {"total_shares": format(q(vault.total_shares), "f")},
        )


def settle_fees(
    session: Session,
    *,
    vault: Vault,
    period_start: datetime,
    period_end: datetime,
    period_key: str,
    now: datetime,
    actor: str = "system",
) -> tuple[FeeAccrual, bool]:
    """Settle one fee period. Returns ``(accrual, replayed)``.

    Instrumentation-only wrapper around ``_settle_fees``: increments
    ``purp_fee_failures_total`` on any exception, then re-raises unchanged.
    """
    try:
        return _settle_fees(
            session,
            vault=vault,
            period_start=period_start,
            period_end=period_end,
            period_key=period_key,
            now=now,
            actor=actor,
        )
    except Exception:
        FEE_FAILURES_TOTAL.inc()
        raise


def _settle_fees(
    session: Session,
    *,
    vault: Vault,
    period_start: datetime,
    period_end: datetime,
    period_key: str,
    now: datetime,
    actor: str = "system",
) -> tuple[FeeAccrual, bool]:
    """Settle one fee period. Returns ``(accrual, replayed)``.

    Must be called with the vault row already locked (or from a context where
    a lock is unnecessary, such as a single-threaded test). Double settlement
    of a period is impossible: the ``(vault_id, period_key)`` unique index
    makes the second writer collide, and the collision replays the winner's
    row instead of charging again. A period with nothing due writes a zero
    ``settled`` accrual -- an auditable "nothing was owed".
    """
    existing = session.exec(
        select(FeeAccrual).where(
            FeeAccrual.vault_id == vault.id, FeeAccrual.period_key == period_key
        )
    ).first()
    if existing is not None:
        return existing, True

    result = require_available(compute_nav(session, vault, now=now))
    preview = compute_accrual(result, vault)

    before = record_snapshot(
        session, vault, now=now, trigger="fee_settlement_before",
        period_key=period_key, result=result,
    )

    accrual = FeeAccrual(
        vault_id=vault.id,
        agent_id=vault.agent_id,
        period_key=period_key,
        period_start=period_start,
        period_end=period_end,
        starting_high_water_mark=preview.high_water_mark,
        ending_share_price=preview.pre_fee_share_price,
        eligible_profit=preview.eligible_profit,
        performance_fee_rate=q(
            div(Decimal(vault.performance_fee_bps), Decimal(10000))
        ),
        gross_performance_fee=preview.gross_fee,
        developer_fee=preview.developer_fee,
        protocol_fee=preview.protocol_fee,
        total_shares=preview.total_shares,
        status="settled",
        settled_at=now,
    )

    _ensure_sqlite_outer_transaction(session)
    nested = session.begin_nested()
    session.add(accrual)
    try:
        session.flush()
        nested.commit()
    except IntegrityError as error:
        nested.rollback()
        if not is_expected_unique_violation(
            error,
            constraint="uq_fee_accrual_period",
            sqlite_columns=(
                "fee_accruals.vault_id",
                "fee_accruals.period_key",
            ),
        ):
            raise
        winner = session.exec(
            select(FeeAccrual).where(
                FeeAccrual.vault_id == vault.id, FeeAccrual.period_key == period_key
            )
        ).one()
        return winner, True

    if preview.gross_fee > 0:
        transaction = VaultTransaction(
            vault_id=vault.id,
            user_id=_developer_user_id(session, vault),
            transaction_type="performance_fee",
            asset="USDC",
            asset_amount=preview.gross_fee,
            share_amount=ZERO,
            share_price=preview.pre_fee_share_price,
            status="completed",
            idempotency_key=fee_settlement_key(period_key),
            completed_at=now,
            metadata_={
                "paper": True,
                "developer_fee": format(preview.developer_fee, "f"),
                "protocol_fee": format(preview.protocol_fee, "f"),
            },
        )
        _guarded_system_insert(session, transaction)
        accrual.settlement_transaction_id = transaction.id

        vault.cash_balance = q(sub(q(vault.cash_balance), preview.gross_fee))
        # The accrual was already inside NAV, so converting it to a cash debit
        # leaves the share price exactly where it was. The new high-water mark
        # is that (unchanged) post-fee price.
        vault.high_water_mark = result.share_price
        accrual.new_high_water_mark = result.share_price
    else:
        accrual.new_high_water_mark = q(vault.high_water_mark)

    vault.updated_at = datetime.now(timezone.utc)
    session.add(vault)
    session.add(accrual)
    session.flush()

    after = record_snapshot(
        session, vault, now=now, trigger="fee_settlement_after", period_key=period_key
    )
    if q(after.share_price) != q(before.share_price):
        # This is the engine's own tripwire, distinct from the invariant job.
        raise V1Error(
            500,
            ErrorCode.ACCOUNTING_MISMATCH,
            "Fee settlement moved the share price",
            {
                "before": format(q(before.share_price), "f"),
                "after": format(q(after.share_price), "f"),
            },
        )

    record_audit_event(
        session,
        actor_id=actor,
        actor_type="system",
        action="vault.fee_settlement",
        resource_type="fee_accrual",
        resource_id=accrual.id or 0,
        after={
            "vault_id": vault.id,
            "period_key": period_key,
            "gross_fee": format(preview.gross_fee, "f"),
            "developer_fee": format(preview.developer_fee, "f"),
            "protocol_fee": format(preview.protocol_fee, "f"),
            "new_high_water_mark": format(q(vault.high_water_mark), "f"),
        },
    )
    return accrual, False


def reverse_settlement(
    session: Session,
    *,
    accrual: FeeAccrual,
    reason: str,
    now: datetime,
    actor: str,
) -> FeeAccrual:
    """Reverse one settled accrual with a compensating pair. Never an edit."""
    if accrual.status != "settled":
        raise V1Error(
            409, ErrorCode.VALIDATION_ERROR, "Only a settled accrual can be reversed"
        )
    already = session.exec(
        select(FeeAccrual).where(FeeAccrual.reversal_of_id == accrual.id)
    ).first()
    if already is not None:
        raise V1Error(
            409,
            ErrorCode.VALIDATION_ERROR,
            "Accrual is already reversed",
            {"reversal_id": already.id},
        )
    vault = session.exec(
        select(Vault).where(Vault.id == accrual.vault_id).with_for_update()
    ).one()

    reversal = FeeAccrual(
        vault_id=accrual.vault_id,
        agent_id=accrual.agent_id,
        period_key=f"{accrual.period_key}:reversal",
        period_start=accrual.period_start,
        period_end=accrual.period_end,
        starting_high_water_mark=q(accrual.starting_high_water_mark),
        ending_share_price=q(accrual.ending_share_price),
        eligible_profit=q(neg(q(accrual.eligible_profit))),
        performance_fee_rate=q(accrual.performance_fee_rate),
        gross_performance_fee=q(neg(q(accrual.gross_performance_fee))),
        developer_fee=q(neg(q(accrual.developer_fee))),
        protocol_fee=q(neg(q(accrual.protocol_fee))),
        total_shares=q(accrual.total_shares),
        reversal_of_id=accrual.id,
        new_high_water_mark=q(accrual.starting_high_water_mark),
        status="reversal",
        settled_at=now,
    )
    session.add(reversal)

    gross = q(accrual.gross_performance_fee)
    if gross > 0:
        transaction = VaultTransaction(
            vault_id=vault.id,
            user_id=_developer_user_id(session, vault),
            transaction_type="performance_fee_reversal",
            asset="USDC",
            asset_amount=gross,
            share_amount=ZERO,
            share_price=q(accrual.ending_share_price),
            status="completed",
            idempotency_key=fee_reversal_key(accrual.id or 0),
            completed_at=now,
            metadata_={"paper": True, "reason": reason[:256]},
        )
        _guarded_system_insert(session, transaction)
        vault.cash_balance = q(add(q(vault.cash_balance), gross))
    vault.high_water_mark = q(accrual.starting_high_water_mark)
    vault.updated_at = datetime.now(timezone.utc)
    session.add(vault)
    session.flush()
    reversal.settlement_transaction_id = (
        transaction.id if gross > 0 else None
    )
    session.flush()

    record_audit_event(
        session,
        actor_id=actor,
        actor_type="admin",
        action="vault.fee_reversal",
        resource_type="fee_accrual",
        resource_id=reversal.id or 0,
        after={
            "reversal_of": accrual.id,
            "gross_fee": format(gross, "f"),
            "restored_high_water_mark": format(q(vault.high_water_mark), "f"),
            "reason": reason[:256],
        },
    )
    return reversal


def _developer_user_id(session: Session, vault: Vault) -> int:
    """The developer's user row anchors fee transactions in the ledger."""
    from ...models import StrategyAgent
    from ..services import get_or_create_user

    agent = session.get(StrategyAgent, vault.agent_id)
    if agent is not None and agent.owner_user_id is not None:
        return agent.owner_user_id
    if agent is not None and agent.owner_address:
        return get_or_create_user(session, agent.owner_address).id
    raise V1Error(
        409, ErrorCode.VALIDATION_ERROR, "Vault has no developer to attribute fees to"
    )
