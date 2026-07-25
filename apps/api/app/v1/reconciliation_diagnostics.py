"""Pure, read-only reconciliation diagnostics (Phase 6 WS2 Task 14).

Owner-mandated: every function in this module only ever *reads* domain and
accounting state and returns structured findings (``Mismatch``) -- none of
them write anything. Admin control 14 (``/v1/admin/reconciliation/run`` in
``admin_routes.py``) is the only caller, and the ONLY writes that endpoint
ever makes are the shared framework's audit event and idempotency record
(``admin_controls.execute_admin_control``), not anything in this module.

Each check below is either:

* REUSED from an existing helper that was already pure and read-only
  (``vaults/invariants.py``'s per-check functions never write -- only
  ``raise_alerts``, which this module never calls, does; ``orders.py``'s
  ``_fill_totals`` only selects; ``accounting.py``'s ``assert_invariants``
  only raises on a bad computed state, it never assigns to a row), or
* REIMPLEMENTED as a fresh, pure comparison when the only existing source of
  that comparison lives inside a mutating function
  (``services/reconciliation.py::record_reconciliation`` engages
  ``AgentTradingAccount.kill_switch``; this module never calls it and never
  touches that table -- ``runtime_state`` below re-derives an analogous,
  paper-vault-scoped coherence check from ``VaultRiskState`` instead, purely
  by reading).

Every finding carries a stable ``code`` (e.g. ``CASH_LEDGER_MISMATCH``) so a
caller can match on outcome without parsing prose.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Sequence, Union

from pydantic import BaseModel, Field, model_validator
from sqlmodel import Session, select

from ..models import Market
from .accounting import assert_invariants
from .errors import V1Error
from .models import (
    FeeAccrual,
    NavSnapshot,
    Order,
    Position,
    Vault,
    VaultRiskState,
)
from .money import add, q
from .orders import _fill_totals
from .vaults.invariants import (
    ZERO,
    _check_fee_splits,
    _check_flow_ledger,
    _check_nav_components,
    _check_paper_balances,
    _check_vault_cash,
)


class DiagnosticCheck(StrEnum):
    CASH = "cash"
    POSITIONS = "positions"
    ORDERS_FILLS = "orders_fills"
    SHARES = "shares"
    VAULT_TOTAL_SHARES = "vault_total_shares"
    NAV = "nav"
    PAPER_BALANCES = "paper_balances"
    FEES = "fees"
    RUNTIME_STATE = "runtime_state"


ALL_CHECKS: tuple[DiagnosticCheck, ...] = tuple(DiagnosticCheck)

Scope = str  # "vault" | "agent" | "market" | "accounting-period" | "global"


@dataclass(frozen=True)
class Mismatch:
    code: str
    check: str
    vault_id: int | None
    message: str
    details: dict


def _mismatch(code: str, check: str, vault_id: int | None, message: str, **details) -> Mismatch:
    return Mismatch(
        code=code,
        check=check,
        vault_id=vault_id,
        message=message,
        details={key: str(value) for key, value in details.items()},
    )


# ---------------------------------------------------------------------------
# Scope resolution -- every resolver only ever SELECTs.
# ---------------------------------------------------------------------------


def resolve_vault_for_agent(session: Session, agent_id: int) -> Vault | None:
    return session.exec(select(Vault).where(Vault.agent_id == agent_id)).first()


def resolve_market(session: Session, market_id: int) -> Market | None:
    return session.get(Market, market_id)


def vaults_for_market(session: Session, market_symbol: str) -> list[Vault]:
    vault_ids = session.exec(
        select(Position.vault_id).where(Position.market == market_symbol).distinct()
    ).all()
    if not vault_ids:
        return []
    return list(session.exec(select(Vault).where(Vault.id.in_(vault_ids))).all())


def vaults_for_period(session: Session, period_key: str) -> list[Vault]:
    from_fees = session.exec(
        select(FeeAccrual.vault_id).where(FeeAccrual.period_key == period_key).distinct()
    ).all()
    from_nav = session.exec(
        select(NavSnapshot.vault_id).where(NavSnapshot.period_key == period_key).distinct()
    ).all()
    vault_ids = sorted(set(from_fees) | set(from_nav))
    if not vault_ids:
        return []
    return list(session.exec(select(Vault).where(Vault.id.in_(vault_ids))).all())


def all_vaults(session: Session) -> list[Vault]:
    return list(session.exec(select(Vault)).all())


# ---------------------------------------------------------------------------
# Individual checks -- each returns a list[Mismatch], never writes.
# ---------------------------------------------------------------------------


def _check_cash(session: Session, vault: Vault) -> list[Mismatch]:
    """REUSED: ``invariants._check_vault_cash`` re-derives cash from the
    transaction + settlement ledger and only ever selects."""
    return [
        _mismatch("CASH_LEDGER_MISMATCH", DiagnosticCheck.CASH, finding.vault_id, finding.message, **finding.details)
        for finding in _check_vault_cash(session, vault)
    ]


def _check_positions(session: Session, vault: Vault) -> list[Mismatch]:
    """REUSED: ``accounting.assert_invariants`` is a pure read-only structural
    check (notional == quantity * mark_price, closed positions hold no
    quantity, etc.) -- it raises rather than mutates, and is never called here
    on anything but an already-persisted row."""
    findings: list[Mismatch] = []
    positions = session.exec(select(Position).where(Position.vault_id == vault.id)).all()
    for position in positions:
        try:
            assert_invariants(position)
        except V1Error as error:
            findings.append(
                _mismatch(
                    "POSITION_INVARIANT_VIOLATION", DiagnosticCheck.POSITIONS, vault.id,
                    error.message, position_id=position.id, market=position.market,
                )
            )
    return findings


def _check_orders_fills(session: Session, vault: Vault) -> list[Mismatch]:
    """REUSED: ``orders._fill_totals`` only SELECTs a single order's fills and
    sums them in Python -- the exact derivation ``_derive_order_from_fills``
    (a mutating writer this module never calls) uses to decide what an order's
    cached totals *should* be. Here the sum is only ever compared, never
    written back."""
    findings: list[Mismatch] = []
    orders = session.exec(select(Order).where(Order.vault_id == vault.id)).all()
    for order in orders:
        filled, fees, notional = _fill_totals(session, order)
        if filled != q(order.filled_quantity):
            findings.append(
                _mismatch(
                    "ORDER_FILLED_QUANTITY_MISMATCH", DiagnosticCheck.ORDERS_FILLS, vault.id,
                    "An order's cached filled_quantity disagrees with its fills",
                    order_id=order.id, expected=filled, cached=q(order.filled_quantity),
                )
            )
        if fees != q(order.fees_paid):
            findings.append(
                _mismatch(
                    "ORDER_FEES_MISMATCH", DiagnosticCheck.ORDERS_FILLS, vault.id,
                    "An order's cached fees_paid disagrees with its fills",
                    order_id=order.id, expected=fees, cached=q(order.fees_paid),
                )
            )
    return findings


def _check_shares(session: Session, vault: Vault) -> list[Mismatch]:
    """REIMPLEMENTED (split from ``invariants._check_share_supply``, which
    folds the negative-balance check and the total-supply check into one
    finding stream): only the per-account negative-balance half, purely
    read-only."""
    from .models import VaultAccount

    findings: list[Mismatch] = []
    balances = session.exec(
        select(VaultAccount.id, VaultAccount.share_balance).where(VaultAccount.vault_id == vault.id)
    ).all()
    for account_id, balance in balances:
        if q(balance) < 0:
            findings.append(
                _mismatch(
                    "SHARE_BALANCE_NEGATIVE", DiagnosticCheck.SHARES, vault.id,
                    "An investor share balance is negative",
                    account_id=account_id, balance=q(balance),
                )
            )
    return findings


def _check_vault_total_shares(session: Session, vault: Vault) -> list[Mismatch]:
    """REIMPLEMENTED (split from ``invariants._check_share_supply``): only the
    sum-equals-total-shares half, purely read-only."""
    from .models import VaultAccount

    balances = session.exec(
        select(VaultAccount.share_balance).where(VaultAccount.vault_id == vault.id)
    ).all()
    total = ZERO
    for balance in balances:
        total = q(add(total, q(balance)))
    if total != q(vault.total_shares):
        return [
            _mismatch(
                "VAULT_TOTAL_SHARES_MISMATCH", DiagnosticCheck.VAULT_TOTAL_SHARES, vault.id,
                "Investor share balances do not sum to the vault's total_shares",
                expected=q(vault.total_shares), actual=total,
            )
        ]
    return []


def _check_nav(session: Session, vault: Vault) -> list[Mismatch]:
    """REUSED: ``invariants._check_nav_components`` re-adds the latest
    complete NavSnapshot's own components and compares to its own recorded
    NAV -- it only selects the latest snapshot, never computes or writes a
    fresh one (unlike control 13's ``compute_nav``/``record_snapshot``,
    which this diagnostic never calls)."""
    return [
        _mismatch("NAV_COMPONENTS_MISMATCH", DiagnosticCheck.NAV, finding.vault_id, finding.message, **finding.details)
        for finding in _check_nav_components(session, vault)
    ]


def _check_fees(session: Session, vault: Vault, *, period_key: str | None) -> list[Mismatch]:
    """When no ``period_key`` is requested (every scope but
    accounting-period), REUSES ``invariants._check_fee_splits`` verbatim -- it
    only selects FeeAccrual rows and the NavSnapshots straddling settlement,
    never writes. In accounting-period scope, REIMPLEMENTS the same two pure
    comparisons restricted to accruals actually carrying the requested
    ``period_key`` (``_check_fee_splits`` has no period filter of its own),
    so a period-scoped run never reports drift from an unrelated period."""
    if period_key is None:
        return [
            _mismatch(
                "FEE_SPLIT_MISMATCH" if finding.check == "fee_split" else "FEE_SETTLEMENT_PRICE_DRIFT",
                DiagnosticCheck.FEES, finding.vault_id, finding.message, **finding.details,
            )
            for finding in _check_fee_splits(session, vault)
        ]

    findings: list[Mismatch] = []
    accruals = session.exec(
        select(FeeAccrual).where(FeeAccrual.vault_id == vault.id, FeeAccrual.period_key == period_key)
    ).all()
    for accrual in accruals:
        if q(add(q(accrual.developer_fee), q(accrual.protocol_fee))) != q(accrual.gross_performance_fee):
            findings.append(
                _mismatch(
                    "FEE_SPLIT_MISMATCH", DiagnosticCheck.FEES, vault.id,
                    "Developer and protocol fees do not sum to the gross fee",
                    accrual_id=accrual.id, period_key=period_key,
                )
            )
        if accrual.status == "settled" and accrual.period_key:
            prices: dict[str, Decimal] = {}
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
            if len(prices) == 2 and prices["fee_settlement_before"] != prices["fee_settlement_after"]:
                findings.append(
                    _mismatch(
                        "FEE_SETTLEMENT_PRICE_DRIFT", DiagnosticCheck.FEES, vault.id,
                        "Fee settlement moved the share price",
                        accrual_id=accrual.id, **{k: str(v) for k, v in prices.items()},
                    )
                )
    return findings


def _check_paper_balances_diag(session: Session) -> list[Mismatch]:
    """REUSED: ``invariants._check_paper_balances`` only selects PaperBalance
    and PaperBalanceEntry rows and compares the cached total to the derived
    ledger sum -- global (user-scoped, not vault-scoped) by construction."""
    return [
        _mismatch("PAPER_BALANCE_LEDGER_MISMATCH" if finding.check == "paper_balance_ledger" else "PAPER_BALANCE_NEGATIVE",
                   DiagnosticCheck.PAPER_BALANCES, None, finding.message, **finding.details)
        for finding in _check_paper_balances(session)
    ]


def _check_runtime_state(session: Session, vault: Vault) -> list[Mismatch]:
    """REIMPLEMENTED, purely by reading: ``VaultRiskState``'s own coherence
    rule (also asserted at the DB level by
    ``ck_vault_risk_state_close_only_coherent``) is re-checked here without
    ever writing to the row -- unlike the drift-driven kill switch in
    ``services/reconciliation.py::record_reconciliation``, which this module
    never calls and which acts on an entirely different table
    (``AgentTradingAccount``, outside the V1 paper-vault domain this control
    surface reconciles)."""
    state = session.get(VaultRiskState, vault.id)
    if state is None:
        return []
    findings: list[Mismatch] = []
    if state.close_only and not state.close_only_reason:
        findings.append(
            _mismatch(
                "RISK_STATE_INCOHERENT", DiagnosticCheck.RUNTIME_STATE, vault.id,
                "close_only is set but close_only_reason is empty",
            )
        )
    if not state.close_only and state.close_only_reason:
        findings.append(
            _mismatch(
                "RISK_STATE_INCOHERENT", DiagnosticCheck.RUNTIME_STATE, vault.id,
                "close_only_reason is set but close_only is false",
                close_only_reason=state.close_only_reason,
            )
        )
    if state.requires_manual_reset and not state.close_only:
        findings.append(
            _mismatch(
                "RISK_STATE_INCOHERENT", DiagnosticCheck.RUNTIME_STATE, vault.id,
                "requires_manual_reset is set while close_only is false",
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DiagnosticsResult:
    mismatches: list[Mismatch]
    vault_ids: list[int]
    duration_ms: float


def run_diagnostics(
    session: Session,
    *,
    scope: Scope,
    vaults: Sequence[Vault],
    checks: Sequence[str],
    period_key: str | None = None,
) -> DiagnosticsResult:
    """Run exactly the requested ``checks`` over exactly the resolved
    ``vaults``, returning structured mismatches. Reads only -- see the module
    docstring."""
    started = time.perf_counter()
    check_set = {DiagnosticCheck(item) for item in checks}
    findings: list[Mismatch] = []

    if DiagnosticCheck.PAPER_BALANCES in check_set and scope == "global":
        findings.extend(_check_paper_balances_diag(session))

    for vault in vaults:
        if DiagnosticCheck.CASH in check_set:
            findings.extend(_check_cash(session, vault))
        if DiagnosticCheck.POSITIONS in check_set:
            findings.extend(_check_positions(session, vault))
        if DiagnosticCheck.ORDERS_FILLS in check_set:
            findings.extend(_check_orders_fills(session, vault))
        if DiagnosticCheck.SHARES in check_set:
            findings.extend(_check_shares(session, vault))
        if DiagnosticCheck.VAULT_TOTAL_SHARES in check_set:
            findings.extend(_check_vault_total_shares(session, vault))
        if DiagnosticCheck.NAV in check_set:
            findings.extend(_check_nav(session, vault))
        if DiagnosticCheck.FEES in check_set:
            findings.extend(_check_fees(session, vault, period_key=period_key))
        if DiagnosticCheck.RUNTIME_STATE in check_set:
            findings.extend(_check_runtime_state(session, vault))

    duration_ms = (time.perf_counter() - started) * 1000
    return DiagnosticsResult(
        mismatches=findings,
        vault_ids=sorted({v.id for v in vaults if v.id is not None}),
        duration_ms=duration_ms,
    )


# ---------------------------------------------------------------------------
# Request schema -- discriminated on `scope`, spec Sec 7 (BINDING).
#
# Every non-global scope member declares its target field REQUIRED (no
# default), so a request that omits it fails Pydantic/FastAPI validation with
# a 422 *before* the endpoint body is ever constructed -- it can never fall
# through to a global run. `scope="global"` is its own union member with no
# target field at all, so global is reachable only by asking for it by name.
# ---------------------------------------------------------------------------


class _ReconciliationRunBase(BaseModel):
    reason: str
    confirm: bool
    expected_state: str | None = None
    checks: list[DiagnosticCheck] = Field(default_factory=lambda: list(ALL_CHECKS))
    # Owner-mandated: no remediation exists in WS2. Defaults to True and an
    # explicit `dry_run=false` is rejected at validation time -- it can never
    # silently become "diagnostic" while looking like the caller asked for a
    # write.
    dry_run: bool = True

    @model_validator(mode="after")
    def _dry_run_must_stay_true(self) -> "_ReconciliationRunBase":
        if self.dry_run is not True:
            raise ValueError(
                "dry_run cannot be disabled -- WS2 has no remediation path; "
                "this control is always diagnostic"
            )
        return self


class VaultScopeRequest(_ReconciliationRunBase):
    scope: Literal["vault"]
    vault_id: int


class AgentScopeRequest(_ReconciliationRunBase):
    scope: Literal["agent"]
    agent_id: int


class MarketScopeRequest(_ReconciliationRunBase):
    scope: Literal["market"]
    market_id: int


class AccountingPeriodScopeRequest(_ReconciliationRunBase):
    scope: Literal["accounting-period"]
    period_key: str


class GlobalScopeRequest(_ReconciliationRunBase):
    scope: Literal["global"]


ReconciliationRunRequest = Annotated[
    Union[
        VaultScopeRequest,
        AgentScopeRequest,
        MarketScopeRequest,
        AccountingPeriodScopeRequest,
        GlobalScopeRequest,
    ],
    Field(discriminator="scope"),
]
