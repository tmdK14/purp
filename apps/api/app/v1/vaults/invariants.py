"""Ledger-derived accounting invariants and critical alerts.

Every check re-derives its expectation from the authoritative ledger tables --
never from a cached column it is trying to validate. A finding means money is
wrong somewhere, so ``raise_alerts`` records it as a critical
``ReconciliationAlert`` and, when the vault has a deployment to attach to,
emits an ``accounting.alert`` runtime event onto the existing SSE surface.

Scope notes:

- Deposit/withdrawal ledger checks cover transactions carrying the Phase 4
  ``{"paper": true}`` metadata flag; baseline rows seeded directly by fixtures
  or earlier phases predate the paper-balance ledger and are exempt.
- A withdrawal with a zero payout writes no ledger entry (a zero credit is
  meaningless), so check 5 requires ``asset_amount > 0``.
- Value checks abstain (rather than guess) while NAV is unavailable.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from ..errors import ErrorCode, V1Error
from ..money import add, mul, neg, q, q_down, sub
from ..observability.metrics import ACCOUNTING_INVARIANT_FAILURES_TOTAL
from ..models import (
    FeeAccrual,
    NavSnapshot,
    PaperBalance,
    PaperBalanceEntry,
    ReconciliationAlert,
    Vault,
    VaultAccount,
    VaultTransaction,
)
from .nav import compute_nav


ZERO = q(Decimal(0))
ULP = Decimal("0.000000000000000001")


@dataclass(frozen=True)
class InvariantFinding:
    check: str
    vault_id: int | None
    message: str
    details: dict


def _finding(check: str, vault_id: int | None, message: str, **details) -> InvariantFinding:
    return InvariantFinding(
        check=check,
        vault_id=vault_id,
        message=message,
        details={key: str(value) for key, value in details.items()},
    )


def _paper_vaults(session: Session, vault_id: int | None) -> list[Vault]:
    statement = select(Vault).where(Vault.mode == "paper")
    if vault_id is not None:
        statement = statement.where(Vault.id == vault_id)
    return list(session.exec(statement).all())


def _check_share_supply(session: Session, vault: Vault) -> list[InvariantFinding]:
    balances = session.exec(
        select(VaultAccount.share_balance).where(VaultAccount.vault_id == vault.id)
    ).all()
    total = ZERO
    findings = []
    for balance in balances:
        balance = q(balance)
        if balance < 0:
            findings.append(
                _finding(
                    "share_nonnegative", vault.id,
                    "An investor share balance is negative", balance=balance,
                )
            )
        total = q(add(total, balance))
    if total != q(vault.total_shares):
        findings.append(
            _finding(
                "share_supply", vault.id,
                "Investor share balances do not sum to the vault total",
                expected=q(vault.total_shares), actual=total,
            )
        )
    return findings


def _check_paper_balances(session: Session) -> list[InvariantFinding]:
    findings = []
    rows = session.exec(select(PaperBalance)).all()
    for row in rows:
        if q(row.balance) < 0:
            findings.append(
                _finding(
                    "paper_balance_nonnegative", None,
                    "A paper balance is negative",
                    user_id=row.user_id, balance=q(row.balance),
                )
            )
        entries = session.exec(
            select(PaperBalanceEntry.amount).where(
                PaperBalanceEntry.user_id == row.user_id
            )
        ).all()
        derived = ZERO
        for amount in entries:
            derived = q(add(derived, q(amount)))
        if derived != q(row.balance):
            findings.append(
                _finding(
                    "paper_balance_ledger", None,
                    "A cached paper balance disagrees with its ledger",
                    user_id=row.user_id, ledger=derived, cached=q(row.balance),
                )
            )
    return findings


def _paper_transactions(
    session: Session, vault: Vault, transaction_type: str
) -> list[VaultTransaction]:
    rows = session.exec(
        select(VaultTransaction).where(
            VaultTransaction.vault_id == vault.id,
            VaultTransaction.transaction_type == transaction_type,
            VaultTransaction.status == "completed",
        )
    ).all()
    return [row for row in rows if row.metadata_.get("paper") is True]


def _check_flow_ledger(
    session: Session,
    vault: Vault,
    *,
    transaction_type: str,
    entry_type: str,
    check: str,
    sign: int,
) -> list[InvariantFinding]:
    findings = []
    for transaction in _paper_transactions(session, vault, transaction_type):
        expected = q(transaction.asset_amount)
        if transaction_type == "withdraw" and expected == 0:
            continue  # zero payouts write no entry, deliberately
        entries = session.exec(
            select(PaperBalanceEntry).where(
                PaperBalanceEntry.entry_type == entry_type,
                PaperBalanceEntry.reference_type == "vault_transaction",
                PaperBalanceEntry.reference_id == transaction.id,
            )
        ).all()
        if len(entries) != 1:
            findings.append(
                _finding(
                    check, vault.id,
                    f"A completed {transaction_type} has {len(entries)} ledger entries",
                    transaction_id=transaction.id,
                )
            )
            continue
        moved = q(entries[0].amount)
        wanted = expected if sign > 0 else q(neg(expected))
        if moved != wanted:
            findings.append(
                _finding(
                    check, vault.id,
                    f"A completed {transaction_type} moved the wrong amount",
                    transaction_id=transaction.id, expected=wanted, actual=moved,
                )
            )
    return findings


def _check_investor_value(
    session: Session, vault: Vault, *, now: datetime
) -> list[InvariantFinding]:
    result = compute_nav(session, vault, now=now)
    if not result.available:
        return []  # abstain: nothing may be valued against missing marks
    findings = []
    accounts = session.exec(
        select(VaultAccount.share_balance).where(VaultAccount.vault_id == vault.id)
    ).all()
    total_value = ZERO
    for balance in accounts:
        total_value = q(add(total_value, q_down(mul(q(balance), result.share_price))))
    # Each account truncates < 1 ulp, and the quantized display price is off by
    # at most half an ulp *per share*, so the derivation drift is bounded by
    # (accounts + total_shares + 1) ulps in either direction.
    tolerance = q(
        mul(add(q(vault.total_shares), Decimal(len(accounts) + 1)), ULP)
    )
    difference = q(sub(result.net_asset_value, total_value))
    if difference < q(neg(tolerance)) or difference > tolerance:
        findings.append(
            _finding(
                "investor_value", vault.id,
                "Investor share values do not re-derive the vault NAV",
                nav=result.net_asset_value, derived=total_value,
                tolerance=tolerance,
            )
        )
    return findings


def _check_nav_components(session: Session, vault: Vault) -> list[InvariantFinding]:
    latest = session.exec(
        select(NavSnapshot)
        .where(NavSnapshot.vault_id == vault.id, NavSnapshot.status == "complete")
        .order_by(NavSnapshot.id.desc())
        .limit(1)
    ).first()
    if latest is None:
        return []
    total = q(
        sub(
            sub(
                q(add(q(add(q(latest.cash_balance), q(latest.position_value))), q(latest.receivables))),
                q(latest.liabilities),
            ),
            q(add(q(latest.accrued_trading_fees), q(latest.accrued_performance_fees))),
        )
    )
    if total != q(latest.net_assets):
        return [
            _finding(
                "nav_components", vault.id,
                "The latest snapshot's components do not re-add to its NAV",
                snapshot_id=latest.id, derived=total, recorded=q(latest.net_assets),
            )
        ]
    return []


def _check_vault_cash(session: Session, vault: Vault) -> list[InvariantFinding]:
    from ..models import Position

    transactions = session.exec(
        select(VaultTransaction.transaction_type, VaultTransaction.asset_amount).where(
            VaultTransaction.vault_id == vault.id,
            VaultTransaction.status == "completed",
        )
    ).all()
    if not transactions:
        return []  # no recorded baseline: abstain, as the Phase 3 check does
    baseline = ZERO
    for transaction_type, amount in transactions:
        amount = q(amount)
        if transaction_type == "deposit":
            baseline = q(add(baseline, amount))
        elif transaction_type == "withdraw":
            baseline = q(sub(baseline, amount))
        elif transaction_type == "performance_fee":
            baseline = q(sub(baseline, amount))
        elif transaction_type == "performance_fee_reversal":
            baseline = q(add(baseline, amount))
    settled = ZERO
    positions = session.exec(
        select(Position.realized_pnl, Position.funding_paid).where(
            Position.vault_id == vault.id
        )
    ).all()
    for realized, funding in positions:
        settled = q(add(settled, q(sub(q(realized), q(funding)))))
    expected = q(add(baseline, settled))
    if q(vault.cash_balance) != expected:
        return [
            _finding(
                "vault_cash_ledger", vault.id,
                "Vault cash disagrees with its transaction and settlement ledger",
                expected=expected, actual=q(vault.cash_balance),
            )
        ]
    return []


def _check_fee_splits(session: Session, vault: Vault) -> list[InvariantFinding]:
    findings = []
    accruals = session.exec(
        select(FeeAccrual).where(FeeAccrual.vault_id == vault.id)
    ).all()
    for accrual in accruals:
        if q(add(q(accrual.developer_fee), q(accrual.protocol_fee))) != q(
            accrual.gross_performance_fee
        ):
            findings.append(
                _finding(
                    "fee_split", vault.id,
                    "Developer and protocol fees do not sum to the gross fee",
                    accrual_id=accrual.id,
                )
            )
        if accrual.status == "settled" and accrual.period_key:
            prices = {}
            for trigger in ("fee_settlement_before", "fee_settlement_after"):
                row = session.exec(
                    select(NavSnapshot).where(
                        NavSnapshot.vault_id == vault.id,
                        NavSnapshot.trigger == trigger,
                        NavSnapshot.period_key == accrual.period_key,
                    )
                ).first()
                if row is not None:
                    prices[trigger] = q(row.share_price)
            if len(prices) == 2 and (
                prices["fee_settlement_before"] != prices["fee_settlement_after"]
            ):
                findings.append(
                    _finding(
                        "fee_settlement_price", vault.id,
                        "Fee settlement moved the share price",
                        accrual_id=accrual.id, **prices,
                    )
                )
    return findings


def run_invariant_checks(
    session: Session, *, vault_id: int | None = None, now: datetime
) -> list[InvariantFinding]:
    """Run every check, returning findings (empty means the books balance)."""
    findings: list[InvariantFinding] = []
    findings.extend(_check_paper_balances(session))
    for vault in _paper_vaults(session, vault_id):
        findings.extend(_check_share_supply(session, vault))
        findings.extend(
            _check_flow_ledger(
                session, vault,
                transaction_type="deposit", entry_type="deposit_debit",
                check="deposit_debited_once", sign=-1,
            )
        )
        findings.extend(
            _check_flow_ledger(
                session, vault,
                transaction_type="withdraw", entry_type="withdrawal_credit",
                check="withdrawal_credited_once", sign=1,
            )
        )
        findings.extend(_check_investor_value(session, vault, now=now))
        findings.extend(_check_nav_components(session, vault))
        findings.extend(_check_vault_cash(session, vault))
        findings.extend(_check_fee_splits(session, vault))
    return findings


def raise_alerts(
    session: Session, findings: list[InvariantFinding]
) -> list[ReconciliationAlert]:
    """Record each finding as a critical alert and surface a runtime event."""
    alerts = []
    for finding in findings:
        alert = ReconciliationAlert(
            vault_id=finding.vault_id,
            check_name=finding.check,
            severity="critical",
            message=finding.message,
            details=finding.details,
        )
        session.add(alert)
        alerts.append(alert)
        _emit_alert_event(session, finding)
        ACCOUNTING_INVARIANT_FAILURES_TOTAL.inc()
    session.flush()
    return alerts


def _latest_deployment_id(session: Session, agent_id: int) -> int | None:
    """Most recent deployment for an agent (relocated from the deleted paper engine)."""
    from ...models import AgentDeployment  # local import: top-level models are heavy

    return session.exec(
        select(AgentDeployment.id)
        .where(AgentDeployment.agent_id == agent_id)
        .order_by(AgentDeployment.id.desc())
        .limit(1)
    ).first()


def _emit_alert_event(session: Session, finding: InvariantFinding) -> None:
    """Best-effort runtime event; the alert row is the durable record."""
    if finding.vault_id is None:
        return
    vault = session.get(Vault, finding.vault_id)
    if vault is None:
        return
    from ..models import RuntimeEvent
    from ..redaction import redact_bounded_details

    deployment_id = _latest_deployment_id(session, vault.agent_id)
    if deployment_id is None:
        return
    session.add(
        RuntimeEvent(
            agent_id=vault.agent_id,
            deployment_id=deployment_id,
            event_type="accounting.alert",
            request_id="invariant-check",
            severity="critical",
            message=f"{finding.check}: {finding.message}"[:512],
            payload=redact_bounded_details(dict(finding.details)),
        )
    )


def assert_clean(session: Session, *, vault_id: int | None = None, now: datetime) -> None:
    """Raise ``ACCOUNTING_MISMATCH`` if any invariant fails. Test helper."""
    findings = run_invariant_checks(session, vault_id=vault_id, now=now)
    if findings:
        raise V1Error(
            500,
            ErrorCode.ACCOUNTING_MISMATCH,
            "Accounting invariants failed",
            {"findings": [f"{f.check}: {f.message}" for f in findings]},
        )
