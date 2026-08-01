"""Assemble a :class:`RiskInput` from authoritative live-domain rows (Plan 3 Task 2).

:func:`build_risk_input` is the thin, well-tested seam between the database and
the pure, dependency-light evaluator in ``purp_trading_core.evaluator``. It reads
the agent's local position and open-order view from the execution ledger (exactly
as the reconciler derives ``_local_positions``), the outstanding-UNKNOWN and
reconciliation-freshness signals, and the agent's lifecycle state, and packs them
-- together with the caller-supplied mandate, effective limits, and account
financials -- into a :class:`RiskInput` for :func:`evaluate_order`.

The evaluator does the deciding; this adapter only gathers facts. It performs no
enforcement of its own and takes no clock reading beyond the ``now`` the caller
threads in. Eligibility and notification readiness are Plan 4 concerns: they
**default to False (fail closed)** and can be injected for tests.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from app.trading.domain.states import AgentState, OrderState
from app.trading.models.execution import (
    OrderIntent,
    ReconciliationIncident,
    VenueOrder,
)
from app.trading.models.live_agent import LiveAgent
from purp_trading_core.evaluator import RiskInput
from purp_trading_core.mandate import MandateSpec

__all__ = ["EffectiveLimits", "build_risk_input"]

#: Unresolved-incident reasons that make reconciliation "not fresh": a critical
#: divergence in positions, orders, or an outstanding UNKNOWN order means the
#: local view can no longer be trusted for new risk.
_STALE_INCIDENT_REASONS = frozenset(
    {"POSITION_MISMATCH", "ORDER_MISMATCH", "UNKNOWN_ORDER"}
)


@dataclass(frozen=True, slots=True)
class EffectiveLimits:
    """The effective (min-governing-layer) caps for one agent.

    Computed by the effective-limit layer (Plan 3 Task 1's
    :func:`purp_trading_core.mandate.effective`) and passed through unchanged.
    ``0`` means unconfigured for the notional/margin caps, mirroring the
    evaluator's zero-is-unconfigured convention.
    """

    leverage: Decimal
    position_notional: Decimal
    order_notional: Decimal
    total_margin: Decimal


def _local_positions(session: Session, live_agent_id: int) -> dict[int, Decimal]:
    """Net signed position per ``market_id`` from filled venue orders.

    Mirrors ``Reconciler._local_positions``: sum each filled venue order's
    ``cumulative_filled_qty`` signed by its intent side, dropping markets that
    net to flat.
    """
    rows = session.exec(
        select(VenueOrder, OrderIntent)
        .join(OrderIntent, VenueOrder.order_intent_id == OrderIntent.id)
        .where(VenueOrder.live_agent_id == live_agent_id)
    ).all()
    positions: dict[int, Decimal] = {}
    for order, intent in rows:
        if order.cumulative_filled_qty == 0:
            continue
        sign = Decimal(1) if intent.side == "buy" else Decimal(-1)
        positions[intent.market_id] = (
            positions.get(intent.market_id, Decimal(0))
            + sign * order.cumulative_filled_qty
        )
    return {k: v for k, v in positions.items() if v != 0}


def _unknown_orders_present(session: Session, live_agent_id: int) -> bool:
    """True if any of the agent's venue orders is in the ``UNKNOWN`` state."""
    row = session.exec(
        select(VenueOrder.id).where(
            VenueOrder.live_agent_id == live_agent_id,
            VenueOrder.state == OrderState.UNKNOWN.value,
        )
    ).first()
    return row is not None


def _reconciliation_fresh(session: Session, live_agent_id: int) -> bool:
    """Fresh unless an unresolved critical position/order/UNKNOWN incident exists."""
    row = session.exec(
        select(ReconciliationIncident.id).where(
            ReconciliationIncident.live_agent_id == live_agent_id,
            ReconciliationIncident.resolved == False,  # noqa: E712 (SQL boolean)
            ReconciliationIncident.severity == "critical",
            ReconciliationIncident.reason.in_(  # type: ignore[attr-defined]
                list(_STALE_INCIDENT_REASONS)
            ),
        )
    ).first()
    return row is None


def build_risk_input(
    session: Session,
    live_agent: LiveAgent,
    *,
    # --- order / intent fields ------------------------------------------
    market: str,
    market_id: int,
    side: str,
    order_type: str,
    reduce_only: bool,
    quantity: Decimal,
    limit_price: Decimal,
    slippage_bps: Decimal,
    expected_pre_position: Decimal,
    max_post_position: Decimal,
    execution_mode: str,
    # --- governing context ----------------------------------------------
    mandate_spec: MandateSpec,
    effective_limits: EffectiveLimits,
    # --- account financials ---------------------------------------------
    nav: Decimal,
    day_start_nav: Decimal,
    peak_nav: Decimal,
    deployed_margin: Decimal,
    now: datetime,
    # --- optional / injectable ------------------------------------------
    is_risk_increasing: bool | None = None,
    eligibility_ok: bool = False,
    notification_ready: bool = False,
) -> RiskInput:
    """Build a :class:`RiskInput` for one order from live-domain rows.

    ``is_risk_increasing`` defaults to ``not reduce_only`` (a reduce-only order
    sheds risk); pass it explicitly to override. ``eligibility_ok`` and
    ``notification_ready`` fail closed (default ``False``) until Plan 4 wires the
    real signals. ``now`` is accepted so the caller and evaluator agree on the
    decision instant; freshness itself is derived from incident rows, not a
    wall-clock read here.
    """
    if is_risk_increasing is None:
        is_risk_increasing = not reduce_only

    positions = _local_positions(session, live_agent.id)
    current_market_position = positions.get(market_id, Decimal(0))
    open_positions_count = len(positions)

    revoked = live_agent.state == AgentState.REVOKED.value
    halted = live_agent.state == AgentState.HALTED.value

    return RiskInput(
        market=market,
        side=side,
        order_type=order_type,
        reduce_only=reduce_only,
        quantity=quantity,
        limit_price=limit_price,
        slippage_bps=slippage_bps,
        expected_pre_position=expected_pre_position,
        max_post_position=max_post_position,
        execution_mode=execution_mode,
        mandate=mandate_spec,
        effective_leverage=effective_limits.leverage,
        effective_position_notional=effective_limits.position_notional,
        effective_order_notional=effective_limits.order_notional,
        effective_total_margin=effective_limits.total_margin,
        current_market_position=current_market_position,
        open_positions_count=open_positions_count,
        deployed_margin=deployed_margin,
        nav=nav,
        day_start_nav=day_start_nav,
        peak_nav=peak_nav,
        halted=halted,
        revoked=revoked,
        reconciliation_fresh=_reconciliation_fresh(session, live_agent.id),
        unknown_orders_present=_unknown_orders_present(session, live_agent.id),
        market_is_stale=False,
        eligibility_ok=eligibility_ok,
        notification_ready=notification_ready,
        is_risk_increasing=is_risk_increasing,
    )
