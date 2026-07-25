"""Withdrawal quote and the transactional withdrawal.

Paper withdrawals settle immediately from simulated cash. That is a property
of *paper* accounting only: nothing here encodes an instant-liquidity promise
a live mode could inherit -- the quote's ``available_liquidity`` field is the
vault's simulated cash and is documented as paper-only.

Locking order matches deposits exactly (vault -> account -> paper balance) so
the two flows cannot deadlock each other.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ...config import settings
from ..audit import record_audit_event
from ..errors import ErrorCode, V1Error
from ..feature_flags import FeatureFlag, emergency_flag_state
from ..idempotency import _ensure_sqlite_outer_transaction, is_expected_unique_violation
from ..money import add, q, sub
from ..models import User, Vault, VaultAccount, VaultTransaction
from ..observability.metrics import WITHDRAWALS_TOTAL
from .deposits import _classify_existing, _existing_transaction, _locked_account
from .nav import NavResult, compute_nav, record_snapshot, require_available
from .shares import payout_for_shares
from . import paper_balances


ZERO = q(Decimal(0))


@dataclass(frozen=True)
class WithdrawalQuote:
    shares_to_burn: Decimal
    share_price: Decimal
    estimated_amount: Decimal
    fee: Decimal
    available_liquidity: Decimal
    quote_expires_at: datetime


def _disabled(message: str) -> V1Error:
    return V1Error(409, ErrorCode.WITHDRAWALS_DISABLED, message)


def _resolve_shares(
    *,
    account: VaultAccount | None,
    shares_requested: Decimal | None,
    withdraw_all: bool,
) -> Decimal:
    if withdraw_all == (shares_requested is not None):
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "Provide exactly one of `shares` or `withdraw_all`",
        )
    held = q(account.share_balance) if account is not None else ZERO
    if withdraw_all:
        shares = held
    else:
        shares = q(shares_requested)
    if shares <= 0:
        raise V1Error(
            409, ErrorCode.INSUFFICIENT_SHARES, "No shares available to withdraw"
        )
    if shares > held:
        raise V1Error(
            409,
            ErrorCode.INSUFFICIENT_SHARES,
            "Share amount exceeds the account balance",
            {"share_balance": format(held, "f")},
        )
    return shares


def _validate_withdrawal(
    session: Session, *, vault: Vault, user: User, result: NavResult
) -> None:
    # Fail-closed: a resolver failure raises uncaught, so the caller's
    # transaction is abandoned with no mutation.
    if not emergency_flag_state(session, FeatureFlag.PAPER_WITHDRAWALS, config=settings).effective:
        raise _disabled("Paper withdrawals are disabled")
    if not vault.withdrawals_enabled:
        raise _disabled("This vault is not processing withdrawals")
    if vault.mode != "paper":
        raise _disabled("Vault is not a paper vault")
    # A zero or negative NAV does NOT block: burning worthless shares for zero
    # is explicit, documented behavior. Only *unavailable* NAV refuses.
    require_available(result)


def quote_withdrawal(
    session: Session,
    *,
    vault: Vault,
    user: User,
    shares_requested: Decimal | None,
    withdraw_all: bool,
    now: datetime,
) -> WithdrawalQuote:
    """Validate everything a withdrawal would validate; change nothing."""
    result = compute_nav(session, vault, now=now)
    account = session.exec(
        select(VaultAccount).where(
            VaultAccount.vault_id == vault.id, VaultAccount.user_id == user.id
        )
    ).first()
    shares = _resolve_shares(
        account=account, shares_requested=shares_requested, withdraw_all=withdraw_all
    )
    _validate_withdrawal(session, vault=vault, user=user, result=result)
    payout = payout_for_shares(shares, result.net_asset_value, result.total_shares)
    return WithdrawalQuote(
        shares_to_burn=shares,
        share_price=result.share_price,
        estimated_amount=payout,
        fee=ZERO,
        # Paper-only observability: the vault's simulated cash. Not a
        # liquidity promise, and never to be read as one by live-mode code.
        available_liquidity=q(vault.cash_balance),
        quote_expires_at=now + timedelta(seconds=settings.v1_quote_ttl_seconds),
    )


def execute_withdrawal(
    session: Session,
    *,
    vault_id: int,
    user: User,
    shares_requested: Decimal | None,
    withdraw_all: bool,
    idempotency_key: str,
    now: datetime,
) -> tuple[VaultTransaction, bool]:
    """Run the withdrawal transaction. Returns ``(transaction, replayed)``."""
    try:
        transaction, replayed = _execute_withdrawal(
            session,
            vault_id=vault_id,
            user=user,
            shares_requested=shares_requested,
            withdraw_all=withdraw_all,
            idempotency_key=idempotency_key,
            now=now,
        )
    except Exception:
        WITHDRAWALS_TOTAL.labels(result="failure").inc()
        raise
    WITHDRAWALS_TOTAL.labels(result="success").inc()
    return transaction, replayed


def _execute_withdrawal(
    session: Session,
    *,
    vault_id: int,
    user: User,
    shares_requested: Decimal | None,
    withdraw_all: bool,
    idempotency_key: str,
    now: datetime,
) -> tuple[VaultTransaction, bool]:
    from ..idempotency import canonical_request_hash

    request_hash = canonical_request_hash(
        {
            "type": "withdraw",
            "vault_id": vault_id,
            "shares": format(q(shares_requested), "f") if shares_requested is not None else None,
            "withdraw_all": bool(withdraw_all),
        }
    )

    existing = _existing_transaction(session, vault_id, user.id, idempotency_key)
    if existing is not None:
        try:
            _classify_existing(existing, "withdraw", request_hash)
        except V1Error as error:
            if error.code != ErrorCode.IDEMPOTENCY_REPLAY:
                raise
            return existing, True

    vault = session.exec(
        select(Vault).where(Vault.id == vault_id).with_for_update()
    ).first()
    if vault is None:
        raise V1Error(404, ErrorCode.VALIDATION_ERROR, "Vault not found")
    account = _locked_account(session, vault.id, user.id)

    result = require_available(compute_nav(session, vault, now=now))
    shares = _resolve_shares(
        account=account, shares_requested=shares_requested, withdraw_all=withdraw_all
    )
    _validate_withdrawal(session, vault=vault, user=user, result=result)
    from .deposits import crystallize_due_fees

    result = crystallize_due_fees(
        session, vault, result, now=now, flow_key=f"{user.id}:{idempotency_key}"
    )

    payout = payout_for_shares(shares, result.net_asset_value, result.total_shares)

    transaction = VaultTransaction(
        vault_id=vault.id,
        user_id=user.id,
        transaction_type="withdraw",
        asset="USDC",
        asset_amount=payout,
        share_amount=shares,
        share_price=result.share_price,
        status="processing",
        idempotency_key=idempotency_key,
        metadata_={
            "paper": True,
            "withdraw_all": withdraw_all,
            "request_hash": request_hash,
        },
    )
    _ensure_sqlite_outer_transaction(session)
    nested = session.begin_nested()
    session.add(transaction)
    try:
        session.flush()
        nested.commit()
    except IntegrityError as error:
        nested.rollback()
        if not is_expected_unique_violation(
            error,
            constraint="uq_vault_transaction_idempotency",
            sqlite_columns=(
                "vault_transactions.vault_id",
                "vault_transactions.user_id",
                "vault_transactions.idempotency_key",
            ),
        ):
            raise
        winner = _existing_transaction(session, vault_id, user.id, idempotency_key)
        if winner is None:
            raise
        try:
            _classify_existing(winner, "withdraw", request_hash)
        except V1Error as replay_error:
            if replay_error.code != ErrorCode.IDEMPOTENCY_REPLAY:
                raise
            return winner, True

    account.share_balance = q(sub(q(account.share_balance), shares))
    account.total_withdrawn = q(add(q(account.total_withdrawn), payout))
    account.updated_at = datetime.now(timezone.utc)
    session.add(account)

    vault.total_shares = q(sub(q(vault.total_shares), shares))
    vault.cash_balance = q(sub(q(vault.cash_balance), payout))
    vault.updated_at = datetime.now(timezone.utc)
    session.add(vault)

    if payout > 0:
        # Exactly one credit per completed withdrawal, keyed by the
        # transaction's idempotency key scoped by vault, so key reuse on
        # another vault is a distinct, valid operation.
        paper_balances.credit(
            session,
            user_id=user.id,
            amount=payout,
            entry_type="withdrawal_credit",
            reference_type="vault_transaction",
            reference_id=transaction.id,
            idempotency_key=f"{vault.id}:{idempotency_key}",
        )

    transaction.status = "completed"
    transaction.completed_at = datetime.now(timezone.utc)
    session.add(transaction)
    session.flush()

    record_snapshot(session, vault, now=now, trigger="withdrawal")
    record_audit_event(
        session,
        actor_id=user.wallet_address,
        action="vault.withdraw",
        resource_type="vault_transaction",
        resource_id=transaction.id or 0,
        after={
            "vault_id": vault.id,
            "shares_burned": format(shares, "f"),
            "amount": format(payout, "f"),
            "share_price": format(q(result.share_price), "f"),
        },
    )
    return transaction, False
