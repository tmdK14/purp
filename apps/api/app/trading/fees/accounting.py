"""Realization accounting + HWM performance-fee events (Plan 4).

The append-only ledger holds every signed accounting component. A realization
event is the only input from which a fee is computed; the fee is computed by the
pure ``purp_trading_core.fees`` core against the cash-flow-adjusted per-agent
high-water mark. Deposits/withdrawals are external cash flows and are excluded
from performance (never profit; never erase losses). Every fee obligation is
created ``ACCRUED_UNPAID`` (no approved collection mechanism exists).

Ledger entry types mapped into the performance components:
    REALIZED_PNL (signed), FUNDING_RECEIVED, FUNDING_PAID, VENUE_FEE,
    TRADING_COST, OTHER_COST, PERFORMANCE_FEE_SETTLED, FEE_REFUND,
    CORRECTION (signed). DEPOSIT/WITHDRAWAL are external cash flows and are
    NOT part of performance.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.fees import (
    FeeEvent,
    FeeLedgerEntry,
    HwmState,
    RealizationEvent,
)
from purp_trading_core.fees import (
    ACCOUNTING_RULESET_VERSION,
    PerformanceComponents,
    compute_fee_event,
)

_ZERO = Decimal(0)

_COMPONENT_BUCKET = {
    "REALIZED_PNL": "realized_pnl",
    "FUNDING_RECEIVED": "funding_received",
    "FUNDING_PAID": "funding_paid",
    "VENUE_FEE": "maker_taker_fees",
    "TRADING_COST": "venue_trading_costs",
    "OTHER_COST": "other_execution_costs",
    "PERFORMANCE_FEE_SETTLED": "prior_performance_fees",
    "FEE_REFUND": "fee_refunds",
    "CORRECTION": "accounting_corrections",
}


@dataclass(frozen=True, slots=True)
class RealizationInput:
    environment: str
    live_agent_id: int
    subaccount_index: int
    realization_source_id: str
    realized_quantity: Decimal
    position_before: Decimal
    position_after: Decimal
    entry_cost_basis: Decimal
    exit_proceeds: Decimal
    funding: Decimal          # signed
    venue_fees: Decimal       # magnitude (>= 0)
    strategy_version: int
    mandate_version: int
    effective_risk_version: int
    reconciliation_ref: str
    canonical_input_hash: str


def _components(session: Session, inp_env: str, agent: int, sub: int) -> PerformanceComponents:
    rows = session.exec(
        select(FeeLedgerEntry).where(
            FeeLedgerEntry.environment == inp_env,
            FeeLedgerEntry.live_agent_id == agent,
            FeeLedgerEntry.subaccount_index == sub,
        )
    ).all()
    acc = {
        "realized_pnl": _ZERO, "funding_received": _ZERO, "funding_paid": _ZERO,
        "maker_taker_fees": _ZERO, "venue_trading_costs": _ZERO,
        "other_execution_costs": _ZERO, "prior_performance_fees": _ZERO,
        "fee_refunds": _ZERO, "accounting_corrections": _ZERO,
        "external_cash_inflows": _ZERO, "external_cash_outflows": _ZERO,
    }
    for r in rows:
        if r.is_external_cash_flow:
            continue  # deposits/withdrawals never enter performance
        bucket = _COMPONENT_BUCKET.get(r.entry_type)
        if bucket is not None:
            acc[bucket] += r.amount
    return PerformanceComponents(**acc)


def current_hwm(session: Session, *, environment: str, agent: int, sub: int) -> tuple[Decimal, int]:
    row = session.exec(
        select(HwmState)
        .where(
            HwmState.environment == environment,
            HwmState.live_agent_id == agent,
            HwmState.subaccount_index == sub,
        )
        .order_by(HwmState.hwm_version.desc())
    ).first()
    if row is None:
        return _ZERO, 0
    return row.hwm_value, row.hwm_version


def record_realization_and_fee(
    session: Session, inp: RealizationInput, *, now: datetime
) -> FeeEvent:
    """Idempotently record a realization, its ledger entries, and the fee event."""
    existing_re = session.exec(
        select(RealizationEvent).where(
            RealizationEvent.realization_source_id == inp.realization_source_id
        )
    ).first()
    if existing_re is not None:
        fe = session.exec(
            select(FeeEvent).where(FeeEvent.realization_event_id == existing_re.id)
        ).first()
        if fe is not None:
            return fe  # fully idempotent

    realized_pnl = inp.exit_proceeds - inp.entry_cost_basis

    re = RealizationEvent(
        environment=inp.environment, live_agent_id=inp.live_agent_id,
        subaccount_index=inp.subaccount_index,
        realization_source_id=inp.realization_source_id,
        realized_quantity=inp.realized_quantity,
        position_before=inp.position_before, position_after=inp.position_after,
        entry_cost_basis=inp.entry_cost_basis, exit_proceeds=inp.exit_proceeds,
        funding=inp.funding, venue_fees=inp.venue_fees,
        strategy_version=inp.strategy_version, mandate_version=inp.mandate_version,
        effective_risk_version=inp.effective_risk_version,
        reconciliation_ref=inp.reconciliation_ref,
        accounting_ruleset_version=ACCOUNTING_RULESET_VERSION,
        canonical_input_hash=inp.canonical_input_hash,
    )
    session.add(re)
    session.flush()  # need re.id

    ref = f"realization:{re.id}"

    def _ledger(entry_type: str, amount: Decimal) -> None:
        session.add(
            FeeLedgerEntry(
                environment=inp.environment, live_agent_id=inp.live_agent_id,
                subaccount_index=inp.subaccount_index, entry_type=entry_type,
                amount=amount, is_external_cash_flow=False,
                reconciliation_ref=inp.reconciliation_ref,
                accounting_ruleset_version=ACCOUNTING_RULESET_VERSION, source_ref=ref,
            )
        )

    _ledger("REALIZED_PNL", realized_pnl)
    if inp.funding >= 0:
        _ledger("FUNDING_RECEIVED", inp.funding)
    else:
        _ledger("FUNDING_PAID", -inp.funding)
    if inp.venue_fees != 0:
        _ledger("VENUE_FEE", abs(inp.venue_fees))
    session.flush()

    components = _components(session, inp.environment, inp.live_agent_id, inp.subaccount_index)
    hwm_prev, hwm_version = current_hwm(
        session, environment=inp.environment, agent=inp.live_agent_id, sub=inp.subaccount_index
    )
    ev = compute_fee_event(components=components, hwm_prev=hwm_prev)

    fee_event = FeeEvent(
        environment=inp.environment, live_agent_id=inp.live_agent_id,
        subaccount_index=inp.subaccount_index, realization_event_id=re.id,
        cumulative_performance=ev.cumulative_performance, hwm_prev=hwm_prev,
        hwm_new=ev.hwm_new, fee_eligible_profit=ev.fee_eligible_profit,
        performance_fee=ev.performance_fee,
        accounting_ruleset_version=ev.ruleset_version,
        obligation_state="ACCRUED_UNPAID", created_at=now, updated_at=now,
    )
    session.add(fee_event)
    session.flush()

    session.add(
        HwmState(
            environment=inp.environment, live_agent_id=inp.live_agent_id,
            subaccount_index=inp.subaccount_index, hwm_version=hwm_version + 1,
            hwm_value=ev.hwm_new, cumulative_performance=ev.cumulative_performance,
            accounting_ruleset_version=ev.ruleset_version, fee_event_id=fee_event.id,
            created_at=now,
        )
    )
    session.commit()
    session.refresh(fee_event)
    return fee_event
