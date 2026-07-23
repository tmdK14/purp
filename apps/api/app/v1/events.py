"""Typed runtime-event emitters for the trade-intent execution path.

Every durable observation the orchestration makes -- an intent received, a risk
verdict, an order submitted, a fill applied, a position moved, an execution that
failed -- is recorded as one :class:`app.v1.models.RuntimeEvent` row through the
emitter for its kind. Keeping the emitters here, rather than inlined in the
orchestration, is what makes three properties checkable in one place:

* **Bounded and redacted.** Every payload passes through
  :func:`app.v1.redaction.redact_bounded_details` before it is stored, so an
  event can never carry an unbounded blob or a secret-shaped string into the
  ``runtime_events`` table, whatever the caller hands it.
* **Decimals are strings.** Money and quantity values are rendered with
  :func:`app.v1.money.qs` (canonical, no exponent) so the JSON column never
  holds a float and the event round-trips to the exact stored value.
* **One vocabulary.** The event-type strings are a wire contract read by
  dashboards; they live in :data:`EVENT_TYPES` so a typo cannot invent a new
  one silently.

The emitters flush but never commit: the orchestration owns the transaction and
decides when the whole unit of work becomes durable.
"""
from __future__ import annotations

from typing import Any

from sqlmodel import Session

from .models import Order, Position, RiskDecision, RuntimeEvent, TradeIntent
from .money import qs
from .redaction import redact_bounded_details
from .runtime_auth import RuntimePrincipal


INTENT_RECEIVED = "runtime.intent.received"
RISK_APPROVED = "runtime.risk.approved"
RISK_REJECTED = "runtime.risk.rejected"
ORDER_SUBMITTED = "runtime.order.submitted"
ORDER_PARTIAL_FILL = "runtime.order.partial_fill"
ORDER_FILL = "runtime.order.fill"
POSITION_OPENED = "runtime.position.opened"
POSITION_CHANGED = "runtime.position.changed"
POSITION_CLOSED = "runtime.position.closed"
EXECUTION_FAILED = "runtime.execution.failed"

EVENT_TYPES = frozenset(
    {
        INTENT_RECEIVED,
        RISK_APPROVED,
        RISK_REJECTED,
        ORDER_SUBMITTED,
        ORDER_PARTIAL_FILL,
        ORDER_FILL,
        POSITION_OPENED,
        POSITION_CHANGED,
        POSITION_CLOSED,
        EXECUTION_FAILED,
    }
)


def _emit(
    session: Session,
    principal: RuntimePrincipal,
    *,
    event_type: str,
    request_id: str,
    message: str,
    payload: dict[str, Any],
    severity: str = "info",
) -> RuntimeEvent:
    """Append one bounded, redacted runtime event and flush it.

    The payload is bounded and secret-redacted here rather than at the call
    site so no emitter can bypass it. The row is flushed, not committed: the
    orchestration's single commit is what makes the whole intent durable.
    """
    event = RuntimeEvent(
        agent_id=principal.agent_id,
        deployment_id=principal.deployment_id,
        event_type=event_type,
        credential_id=principal.credential_id,
        request_id=request_id,
        severity=severity,
        message=message[:512],
        payload=redact_bounded_details(payload),
    )
    session.add(event)
    session.flush()
    return event


def emit_intent_received(
    session: Session,
    principal: RuntimePrincipal,
    intent: TradeIntent,
    *,
    request_id: str,
) -> RuntimeEvent:
    return _emit(
        session,
        principal,
        event_type=INTENT_RECEIVED,
        request_id=request_id,
        message="Trade intent received",
        payload={
            "trade_intent_id": intent.id,
            "client_intent_id": intent.client_intent_id,
            "market": intent.market,
            "action": intent.action,
            "side": intent.side,
            "order_type": intent.order_type,
            "reason": intent.reason,
        },
    )


def emit_risk_approved(
    session: Session,
    principal: RuntimePrincipal,
    intent: TradeIntent,
    decision: RiskDecision,
    *,
    request_id: str,
) -> RuntimeEvent:
    return _emit(
        session,
        principal,
        event_type=RISK_APPROVED,
        request_id=request_id,
        message="Trade intent approved by risk engine",
        payload={
            "trade_intent_id": intent.id,
            "risk_decision_id": decision.id,
            "market": intent.market,
        },
    )


def emit_risk_rejected(
    session: Session,
    principal: RuntimePrincipal,
    intent: TradeIntent,
    decision: RiskDecision,
    *,
    request_id: str,
) -> RuntimeEvent:
    payload: dict[str, Any] = {
        "trade_intent_id": intent.id,
        "risk_decision_id": decision.id,
        "reason_code": decision.reason_code,
        "rejected_rule": decision.rejected_rule,
    }
    if decision.limit_value is not None:
        payload["limit_value"] = qs(decision.limit_value)
    if decision.requested_value is not None:
        payload["requested_value"] = qs(decision.requested_value)
    return _emit(
        session,
        principal,
        event_type=RISK_REJECTED,
        request_id=request_id,
        message=decision.human_message or "Trade intent rejected by risk engine",
        payload=payload,
        severity="warning",
    )


def emit_order_submitted(
    session: Session,
    principal: RuntimePrincipal,
    order: Order,
    *,
    request_id: str,
) -> RuntimeEvent:
    return _emit(
        session,
        principal,
        event_type=ORDER_SUBMITTED,
        request_id=request_id,
        message="Order submitted to the execution adapter",
        payload={
            "order_id": order.id,
            "trade_intent_id": order.trade_intent_id,
            "market": order.market,
            "side": order.side,
            "action": order.action,
            "order_type": order.order_type,
            "venue": order.venue,
            "quantity": qs(order.quantity),
            "notional": qs(order.notional),
        },
    )


def emit_order_fill(
    session: Session,
    principal: RuntimePrincipal,
    order: Order,
    *,
    request_id: str,
    partial: bool,
) -> RuntimeEvent:
    return _emit(
        session,
        principal,
        event_type=ORDER_PARTIAL_FILL if partial else ORDER_FILL,
        request_id=request_id,
        message="Order partially filled" if partial else "Order filled",
        payload={
            "order_id": order.id,
            "trade_intent_id": order.trade_intent_id,
            "market": order.market,
            "status": order.status,
            "filled_quantity": qs(order.filled_quantity),
            "remaining_quantity": qs(order.remaining_quantity),
            "average_fill_price": (
                qs(order.average_fill_price)
                if order.average_fill_price is not None
                else None
            ),
            "fees_paid": qs(order.fees_paid),
        },
    )


def emit_position_event(
    session: Session,
    principal: RuntimePrincipal,
    position: Position,
    *,
    request_id: str,
    kind: str,
) -> RuntimeEvent:
    """Emit one of the three position lifecycle events.

    ``kind`` is ``"opened"``, ``"changed"`` or ``"closed"``; the orchestration
    decides which by comparing the pre-execution and post-fill position state,
    so the choice is made where both are known rather than re-derived here.
    """
    event_type = {
        "opened": POSITION_OPENED,
        "changed": POSITION_CHANGED,
        "closed": POSITION_CLOSED,
    }[kind]
    return _emit(
        session,
        principal,
        event_type=event_type,
        request_id=request_id,
        message=f"Position {kind}",
        payload={
            "position_id": position.id,
            "market": position.market,
            "side": position.side,
            "status": position.status,
            "quantity": qs(position.quantity),
            "entry_price": qs(position.entry_price),
            "notional": qs(position.notional),
            "realized_pnl": qs(position.realized_pnl),
            "unrealized_pnl": qs(position.unrealized_pnl),
        },
    )


def emit_execution_failed(
    session: Session,
    principal: RuntimePrincipal,
    intent: TradeIntent,
    *,
    request_id: str,
    reason: str,
    details: dict[str, Any] | None = None,
) -> RuntimeEvent:
    payload: dict[str, Any] = {
        "trade_intent_id": intent.id,
        "market": intent.market,
        "reason": reason,
    }
    if details:
        payload["details"] = details
    return _emit(
        session,
        principal,
        event_type=EXECUTION_FAILED,
        request_id=request_id,
        message="Execution failed after risk approval",
        payload=payload,
        severity="error",
    )


__all__ = [
    "EVENT_TYPES",
    "INTENT_RECEIVED",
    "RISK_APPROVED",
    "RISK_REJECTED",
    "ORDER_SUBMITTED",
    "ORDER_PARTIAL_FILL",
    "ORDER_FILL",
    "POSITION_OPENED",
    "POSITION_CHANGED",
    "POSITION_CLOSED",
    "EXECUTION_FAILED",
    "emit_intent_received",
    "emit_risk_approved",
    "emit_risk_rejected",
    "emit_order_submitted",
    "emit_order_fill",
    "emit_position_event",
    "emit_execution_failed",
]
