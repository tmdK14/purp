"""Deposit quote and the transactional deposit.

A quote validates everything and changes nothing. A deposit runs one database
transaction that recomputes NAV under the vault row lock, debits the paper
balance exactly once, mints by the exact share ratio, and records a
``deposit`` NAV snapshot. Two concurrent deposits cannot overshoot capacity
because both must hold the vault lock through their capacity check and their
``total_shares`` write.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ...config import settings
from ...models import StrategyAgent
from ..audit import record_audit_event
from ..errors import ErrorCode, V1Error
from ..feature_flags import FeatureFlag, emergency_flag_state
from ..idempotency import _ensure_sqlite_outer_transaction, is_expected_unique_violation
from ..money import add, div, mul, neg, q, sub
from ..models import User, Vault, VaultAccount, VaultTransaction
from ..observability.metrics import DEPOSITS_TOTAL
from .nav import NavResult, compute_nav, record_snapshot, require_available
from .shares import shares_for_deposit
from . import paper_balances


RISK_ACK_TEXT = (
    "Paper trading only. Simulated balances have no monetary value. "
    "Agent performance is simulated and is not investment advice."
)

# Agent states that may accept investor deposits: the agent must be live on
# the paper track. Draft, failed and archived agents never take new money.
_ELIGIBLE_AGENT_STATUSES = frozenset({
    "profiling", "routing", "testing", "ready", "paper", "shadow", "paused",
})

_TXN_CONSTRAINT = "uq_vault_transaction_idempotency"
_TXN_SQLITE_COLUMNS = (
    "vault_transactions.vault_id",
    "vault_transactions.user_id",
    "vault_transactions.idempotency_key",
)


@dataclass(frozen=True)
class DepositQuote:
    amount: Decimal
    share_price: Decimal
    estimated_shares: Decimal
    performance_fee_bps: int
    protocol_fee_share_bps: int
    vault_mode: str
    quote_expires_at: datetime
    risk_acknowledgement: str


def _disabled(message: str) -> V1Error:
    return V1Error(409, ErrorCode.DEPOSITS_DISABLED, message)


def _validate_deposit(
    session: Session,
    *,
    vault: Vault,
    user: User,
    amount: Decimal,
    result: NavResult,
    account: VaultAccount | None,
) -> None:
    """The full validation list, in its documented order."""
    # Fail-closed by construction: a resolver failure (e.g. a DB error) raises
    # here and is never caught, so the caller's transaction is abandoned with
    # no mutation rather than silently falling back to the env baseline.
    if not emergency_flag_state(session, FeatureFlag.PAPER_DEPOSITS, config=settings).effective:
        raise _disabled("Paper deposits are disabled")
    if not vault.deposits_enabled:
        raise _disabled("This vault is not accepting deposits")
    if vault.status != "active" or vault.mode != "paper":
        raise _disabled("Vault is not open for paper deposits")
    agent = session.get(StrategyAgent, vault.agent_id)
    if agent is None or agent.status not in _ELIGIBLE_AGENT_STATUSES:
        raise _disabled("Vault's agent is not eligible for deposits")

    if amount <= 0:
        raise V1Error(409, ErrorCode.VALIDATION_ERROR, "Deposit amount must be positive")
    minimum = q(vault.minimum_deposit)
    if minimum > 0 and amount < minimum:
        raise V1Error(
            409,
            ErrorCode.VALIDATION_ERROR,
            "Deposit is below the vault minimum",
            {"minimum_deposit": format(minimum, "f")},
        )
    maximum = q(vault.maximum_deposit_per_user)
    if maximum > 0:
        deposited = q(account.total_deposited) if account is not None else q(Decimal(0))
        withdrawn = q(account.total_withdrawn) if account is not None else q(Decimal(0))
        net_after = q(add(q(sub(deposited, withdrawn)), amount))
        if net_after > maximum:
            raise V1Error(
                409,
                ErrorCode.VALIDATION_ERROR,
                "Deposit exceeds the per-user maximum",
                {"maximum_deposit_per_user": format(maximum, "f")},
            )

    require_available(result)
    if q(result.total_shares) > 0 and q(result.net_asset_value) <= 0:
        raise V1Error(
            409,
            ErrorCode.VAULT_INSOLVENT,
            "Vault has no positive net asset value; shares cannot be priced",
        )

    capacity = q(vault.capacity)
    if capacity > 0 and q(add(q(result.net_asset_value), amount)) > capacity:
        raise V1Error(
            409,
            ErrorCode.CAPACITY_EXCEEDED,
            "Deposit would exceed the vault's capacity",
            {
                "capacity": format(capacity, "f"),
                "net_asset_value": format(q(result.net_asset_value), "f"),
            },
        )

    balance = paper_balances.get_balance(session, user.id)
    if q(balance.balance) < amount:
        raise V1Error(
            409,
            ErrorCode.INSUFFICIENT_BALANCE,
            "Insufficient paper balance for this deposit",
            {"balance": format(q(balance.balance), "f")},
        )


def _account_for(session: Session, vault_id: int, user_id: int) -> VaultAccount | None:
    return session.exec(
        select(VaultAccount).where(
            VaultAccount.vault_id == vault_id, VaultAccount.user_id == user_id
        )
    ).first()


def _locked_account(session: Session, vault_id: int, user_id: int) -> VaultAccount:
    account = session.exec(
        select(VaultAccount)
        .where(VaultAccount.vault_id == vault_id, VaultAccount.user_id == user_id)
        .with_for_update()
    ).first()
    if account is not None:
        return account
    account = VaultAccount(vault_id=vault_id, user_id=user_id)
    session.add(account)
    session.flush()
    return account


def quote_deposit(
    session: Session,
    *,
    vault: Vault,
    user: User,
    amount: Decimal,
    now: datetime,
) -> DepositQuote:
    """Validate everything a deposit would validate; change nothing."""
    amount = q(amount)
    result = compute_nav(session, vault, now=now)
    account = _account_for(session, vault.id, user.id)
    _validate_deposit(
        session, vault=vault, user=user, amount=amount, result=result, account=account
    )
    minted = shares_for_deposit(amount, result.net_asset_value, result.total_shares)
    return DepositQuote(
        amount=amount,
        share_price=result.share_price,
        estimated_shares=minted,
        performance_fee_bps=vault.performance_fee_bps,
        protocol_fee_share_bps=vault.protocol_fee_share_bps,
        vault_mode=vault.mode,
        quote_expires_at=now + timedelta(seconds=settings.v1_quote_ttl_seconds),
        risk_acknowledgement=RISK_ACK_TEXT,
    )


def _existing_transaction(
    session: Session, vault_id: int, user_id: int, idempotency_key: str
) -> VaultTransaction | None:
    return session.exec(
        select(VaultTransaction).where(
            VaultTransaction.vault_id == vault_id,
            VaultTransaction.user_id == user_id,
            VaultTransaction.idempotency_key == idempotency_key,
        )
    ).first()


def _classify_existing(
    existing: VaultTransaction,
    transaction_type: str,
    request_hash: str | None = None,
) -> VaultTransaction:
    """Raise REPLAY for the same operation, CONFLICT for anything else.

    The canonical request hash (the platform's ``canonical_request_hash``)
    is written into the transaction's metadata at creation; a retry carrying
    the same key with a materially different payload is a conflict, exactly
    as ``idempotency._raise_existing_claim`` treats management mutations.
    """
    if existing.transaction_type != transaction_type or existing.status != "completed":
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Idempotency key was used by another operation",
            {"transaction_id": existing.id, "status": existing.status},
        )
    stored_hash = existing.metadata_.get("request_hash")
    if request_hash is not None and stored_hash is not None and stored_hash != request_hash:
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Idempotency key was used with another payload",
            {"transaction_id": existing.id},
        )
    raise V1Error(
        409,
        ErrorCode.IDEMPOTENCY_REPLAY,
        "Deposit already completed",
        {"transaction_id": existing.id},
    )


def crystallize_due_fees(
    session: Session, vault: Vault, result: NavResult, *, now: datetime, flow_key: str
) -> NavResult:
    """Settle any accrued performance fee before a mint or burn.

    Without this, an investor entering above the high-water mark would grow
    the accrued fee against their own principal and move the share price at
    deposit time -- the classic global-HWM crystallization defect (caught by
    scenario S14). Settling first is price-neutral (the accrual was already
    inside NAV), leaves an auditable ``flow:`` fee record, and resets the mark
    so the flow prices at exactly the post-fee value.
    """
    if q(result.accrued_performance_fees) <= 0:
        return result
    from .fees import settle_fees

    settle_fees(
        session,
        vault=vault,
        period_start=now,
        period_end=now,
        period_key=f"flow:{flow_key}",
        now=now,
        actor="flow-crystallization",
    )
    return require_available(compute_nav(session, vault, now=now))


def _check_tolerance(result: NavResult, quoted_share_price: Decimal | None) -> None:
    if quoted_share_price is None:
        return
    quoted = q(quoted_share_price)
    if quoted <= 0:
        raise V1Error(409, ErrorCode.VALIDATION_ERROR, "Quoted share price must be positive")
    difference = q(sub(result.share_price, quoted))
    if difference < 0:
        difference = q(neg(difference))
    drift = q(div(difference, quoted))
    tolerance = q(div(Decimal(settings.v1_deposit_quote_tolerance_bps), Decimal(10000)))
    if drift > tolerance:
        raise V1Error(
            409,
            ErrorCode.QUOTE_TOLERANCE_EXCEEDED,
            "Share price moved beyond the quote tolerance; request a fresh quote",
            {
                "current_share_price": format(result.share_price, "f"),
                "quoted_share_price": format(quoted, "f"),
                "tolerance_bps": settings.v1_deposit_quote_tolerance_bps,
            },
        )


def execute_deposit(
    session: Session,
    *,
    vault_id: int,
    user: User,
    amount: Decimal,
    idempotency_key: str,
    quoted_share_price: Decimal | None,
    now: datetime,
) -> tuple[VaultTransaction, bool]:
    """Run the deposit transaction. Returns ``(transaction, replayed)``.

    The caller owns the commit. Everything here happens under the vault row
    lock so a concurrent deposit re-reads NAV and capacity only after this
    one's mint is visible. Instrumentation only -- no commit happens here on
    the metrics path; the caller still owns and issues the real commit.
    """
    try:
        transaction, replayed = _execute_deposit(
            session,
            vault_id=vault_id,
            user=user,
            amount=amount,
            idempotency_key=idempotency_key,
            quoted_share_price=quoted_share_price,
            now=now,
        )
    except Exception:
        DEPOSITS_TOTAL.labels(result="failure").inc()
        raise
    DEPOSITS_TOTAL.labels(result="success").inc()
    return transaction, replayed


def _execute_deposit(
    session: Session,
    *,
    vault_id: int,
    user: User,
    amount: Decimal,
    idempotency_key: str,
    quoted_share_price: Decimal | None,
    now: datetime,
) -> tuple[VaultTransaction, bool]:
    amount = q(amount)
    from ..idempotency import canonical_request_hash

    request_hash = canonical_request_hash(
        {"type": "deposit", "vault_id": vault_id, "amount": format(amount, "f")}
    )

    existing = _existing_transaction(session, vault_id, user.id, idempotency_key)
    if existing is not None:
        try:
            _classify_existing(existing, "deposit", request_hash)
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
    _validate_deposit(
        session, vault=vault, user=user, amount=amount, result=result, account=account
    )
    _check_tolerance(result, quoted_share_price)
    result = crystallize_due_fees(
        session, vault, result, now=now, flow_key=f"{user.id}:{idempotency_key}"
    )

    if q(result.total_shares) == 0 and q(vault.high_water_mark) != q(Decimal(1)):
        # First mint into an empty vault opens a new economic generation at
        # the initial price of 1.00. The previous generation's high-water
        # mark belongs to a share series that no longer exists; carrying it
        # over would silently exempt the new generation's first band of
        # profit from the performance fee. Any fee the old generation owed
        # was crystallized before its final burn.
        vault.high_water_mark = q(Decimal(1))
        session.add(vault)

    minted = shares_for_deposit(amount, result.net_asset_value, result.total_shares)

    transaction = VaultTransaction(
        vault_id=vault.id,
        user_id=user.id,
        transaction_type="deposit",
        asset="USDC",
        asset_amount=amount,
        share_amount=q(Decimal(0)),
        share_price=result.share_price,
        status="processing",
        idempotency_key=idempotency_key,
        metadata_={"paper": True, "request_hash": request_hash},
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
            error, constraint=_TXN_CONSTRAINT, sqlite_columns=_TXN_SQLITE_COLUMNS
        ):
            raise
        winner = _existing_transaction(session, vault_id, user.id, idempotency_key)
        if winner is None:
            raise
        try:
            _classify_existing(winner, "deposit", request_hash)
        except V1Error as replay_error:
            if replay_error.code != ErrorCode.IDEMPOTENCY_REPLAY:
                raise
            return winner, True

    # Exactly one debit per completed deposit: the ledger entry carries the
    # deposit's key scoped by vault, so a racing retry cannot debit twice and
    # the same key reused on another vault is a distinct, valid operation.
    paper_balances.debit(
        session,
        user_id=user.id,
        amount=amount,
        entry_type="deposit_debit",
        reference_type="vault_transaction",
        reference_id=transaction.id,
        idempotency_key=f"{vault.id}:{idempotency_key}",
    )

    vault.cash_balance = q(add(q(vault.cash_balance), amount))
    vault.total_shares = q(add(q(vault.total_shares), minted))
    vault.updated_at = datetime.now(timezone.utc)
    session.add(vault)

    previous_shares = q(account.share_balance)
    account.share_balance = q(add(previous_shares, minted))
    account.total_deposited = q(add(q(account.total_deposited), amount))
    total_cost = q(
        add(q(mul(q(account.average_entry_share_price), previous_shares)), amount)
    )
    if q(account.share_balance) > 0:
        account.average_entry_share_price = q(div(total_cost, q(account.share_balance)))
    account.updated_at = datetime.now(timezone.utc)
    session.add(account)

    transaction.share_amount = minted
    transaction.status = "completed"
    transaction.completed_at = datetime.now(timezone.utc)
    session.add(transaction)
    session.flush()

    record_snapshot(session, vault, now=now, trigger="deposit")
    record_audit_event(
        session,
        actor_id=user.wallet_address,
        action="vault.deposit",
        resource_type="vault_transaction",
        resource_id=transaction.id or 0,
        after={
            "vault_id": vault.id,
            "amount": format(amount, "f"),
            "shares_minted": format(minted, "f"),
            "share_price": format(result.share_price, "f"),
        },
    )
    return transaction, False
