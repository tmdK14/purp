"""Trade-intent orchestration: intent -> risk -> paper execution -> events.

This module owns the one path a live trade intent takes through the V1 backend.
It is the seam every other Phase 3 contract was built to plug into, and its whole
job is to run them in the one order that keeps the durable record honest:

    1. preclassify idempotency (a live claim short-circuits before any work);
    2. payload size + schema validation and the paper-only environment gate;
    3. claim idempotency durably (the savepoint discipline lives in
       ``idempotency`` -- a rejected claim must never leak a processing row);
    4. persist the ``TradeIntent`` as ``validating`` and emit
       ``runtime.intent.received``;
    5. load the risk context, build the sized :class:`IntentPlan`, evaluate the
       ordered rules, and persist the one :class:`RiskDecision`;
    6. on rejection: the intent is already ``rejected`` (persist_decision stamped
       it), so emit ``runtime.risk.rejected``, fire any state transition the
       rejection triggers, complete idempotency with the rejection body, COMMIT,
       then raise. **The rejection is durable on purpose** -- a rejected intent
       is a recorded fact with its decision, not a rollback;
    7. on approval: emit ``runtime.risk.approved``, submit through the paper
       adapter under a savepoint, emit the order / fill / position events the
       outcome produced, and advance the intent's status;
    8. complete idempotency with the final body and COMMIT once.

Partial state on execution failure
-----------------------------------
The decision is persisted and flushed *before* the adapter is called. If the
adapter raises, the order may or may not exist. The adapter call is wrapped in a
SAVEPOINT so its rollback discards any half-written order / fill / position rows
**without** discarding the already-durable decision. The intent is then stamped
``failed``, ``runtime.execution.failed`` is emitted, idempotency is completed
with a 502-shaped body, and the whole thing commits. The invariant this protects
is: an approved intent never ends with status ``approved`` and no terminal
outcome recorded -- it is always ``completed``, ``ordered``, or ``failed``.

Infrastructure failures (market data or vault context unavailable) are different:
they surface from ``load_risk_context`` as a hard :class:`V1Error` *before* a
decision exists, so the whole transaction is rolled back and nothing durable is
written -- there is no decision to record, so there is no rejected intent either.
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any, cast

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..config import settings
from . import events
from .errors import ErrorCode, V1Error
from .execution.interface import OrderRequest, OrderResult, adapter_for
from .execution.interface import fill_direction
from .idempotency import (
    claim_idempotency,
    complete_idempotency,
    is_expected_unique_violation,
    preclassify_idempotency,
)
from .models import Order, Position, RiskDecision, TradeIntent, utcnow
from .money import div, mul, q, qs
from .redaction import redact_secrets
from .risk.codes import RiskRejectionCode
from .risk.context import RiskContext, load_risk_context
from .risk.engine import DuplicateDecisionError, RiskEvaluation, evaluate, persist_decision
from .risk.rules import IntentPlan
from .risk.state import on_daily_loss_breached, on_drawdown_breached
from .runtime_auth import RuntimePrincipal
from .runtime_telemetry import (
    _client_intent_conflict,
    _deployment_key_conflict,
    _require_payload_size,
    _restricted_live_vault,
)
from .schemas import (
    OrderOut,
    RiskDecisionOut,
    TradeIntentOut,
    TradeIntentRequest,
)


# The idempotency endpoint namespace is shared with the Phase 2 structural path
# so a readiness probe and a live intent using the same key still collide: the
# deployment-scoped unique indexes on ``trade_intents`` are keyed the same way.
ENDPOINT = "runtime.trade-intents"

# Only these two actions add exposure. ``is_risk_increasing`` is derived from
# the action alone (per the task brief): open/increase increase risk, reduce/
# close shed it. The engine's rule 12 cross-checks this against the action so an
# incoherent plan cannot slip past the exposure rules.
_RISK_INCREASING_ACTIONS = frozenset({"open", "increase"})

# The risk engine's rule 3 (``rule_scope_present``) gates order placement on the
# internal ``orders:write`` scope, which is not part of the credential-facing
# runtime vocabulary. The endpoint has already proved the credential carries the
# wire scope for proposing a trade (``trade:propose``); reaching this module is
# that proof, so the orchestration bridges the two by presenting the risk engine
# a principal that carries the internal scope. Doing it here -- not by widening
# the credential vocabulary -- keeps ``orders:write`` un-grantable to a runtime.
_ENGINE_WRITE_SCOPE = "orders:write"

_ZERO = q(Decimal(0))


def _engine_principal(principal: RuntimePrincipal) -> RuntimePrincipal:
    """The principal the risk engine sees: the caller's, plus ``orders:write``."""
    return replace(principal, scopes=principal.scopes | {_ENGINE_WRITE_SCOPE})


def _reference_price(context: RiskContext, action: str, side: str) -> Decimal:
    """The book price the intent is sized and priced against.

    Sizing must use the same reference the fill will cross, or a notional-sized
    order would ask for a quantity the fill then reprices. The fill direction
    (``fill_direction``) decides the side of the book:

    * a buy leg -- ``open``/``increase`` **long**, ``reduce``/``close`` **short**
      -- lifts the **ask**;
    * a sell leg -- ``open``/``increase`` **short**, ``reduce``/``close`` **long**
      -- hits the **bid**.

    which is exactly "ask for a long open/increase and a short reduce/close, bid
    for the reverse".
    """
    direction = fill_direction(action, side)
    book = context.market
    return book.ask if direction == "long" else book.bid


def _build_plan(context: RiskContext, request: TradeIntentRequest) -> IntentPlan:
    """Turn a validated request and the context into the sized plan the rules see.

    Exactly one of ``notional_usd`` / ``quantity`` arrives for an opening or
    reducing intent; the other is derived from the reference price via the money
    helpers (never a float). A ``close`` carries no sizing at all -- it is sized
    from the open position it flattens, and when there is no such position the
    plan is left zero-sized so the engine rejects it (rule 1 / rule 14) *before*
    the adapter is ever reached.
    """
    reference = _reference_price(context, request.action, request.side)
    is_risk_increasing = request.action in _RISK_INCREASING_ACTIONS

    if request.action == "close":
        position = context.positions.get(request.market)
        if position is not None:
            quantity = q(position.quantity)
            notional = q(mul(quantity, reference))
        else:
            quantity = _ZERO
            notional = _ZERO
    elif request.quantity is not None:
        quantity = q(request.quantity)
        notional = q(mul(quantity, reference))
    else:
        notional = q(cast(Decimal, request.notional_usd))
        quantity = q(div(notional, reference))

    return IntentPlan(
        market=request.market,
        action=request.action,
        side=request.side,
        order_type=request.order_type,
        quantity=quantity,
        notional=notional,
        limit_price=q(request.limit_price) if request.limit_price is not None else None,
        reduce_only=request.reduce_only,
        time_in_force=request.time_in_force,
        is_risk_increasing=is_risk_increasing,
        now=context.now,
    )


def _map_reserved_codes(
    evaluation: RiskEvaluation, context: RiskContext
) -> RiskEvaluation:
    """Produce the one reserved code the pure rules cannot.

    ``rule_close_only`` (rule 25) rejects every risk-increasing action while the
    vault is close-only, always with ``CLOSE_ONLY_MODE``. But a vault that went
    close-only because the runtime *disconnected* is a distinct, reserved
    condition -- ``RUNTIME_DISCONNECTED`` -- which no pure rule can know about
    because the reason lives on the mutable risk-state row, not in the rule's
    inputs. This is the one place that code is finally produced: post-evaluation,
    by re-labelling a ``CLOSE_ONLY_MODE`` rejection when the close-only reason is
    ``"disconnected"``. The evaluation is frozen, so a new one is returned.
    """
    if (
        evaluation.code is RiskRejectionCode.CLOSE_ONLY_MODE
        and context.state.close_only_reason == "disconnected"
    ):
        return replace(evaluation, code=RiskRejectionCode.RUNTIME_DISCONNECTED)
    return evaluation


def _persist_intent(
    session: Session,
    principal: RuntimePrincipal,
    request: TradeIntentRequest,
    key: str,
    vault_id: int,
) -> TradeIntent:
    """Insert the ``validating`` intent, translating a unique collision to a 409."""
    metadata = cast(dict[str, Any], redact_secrets(request.metadata))
    metadata.update({"phase": "runtime", "execution_enabled": True})
    intent = TradeIntent(
        agent_id=principal.agent_id,
        agent_version_id=principal.agent_version_id,
        deployment_id=principal.deployment_id,
        vault_id=vault_id,
        client_intent_id=request.client_intent_id,
        idempotency_key=key,
        market=request.market,
        action=request.action,
        side=request.side,
        intent_type="trade",
        order_type=request.order_type,
        requested_notional=request.notional_usd,
        requested_quantity=request.quantity,
        limit_price=request.limit_price,
        stop_price=None,
        time_in_force=request.time_in_force,
        reduce_only=request.reduce_only,
        reason=cast(str, redact_secrets(request.reason)),
        confidence=request.confidence,
        metadata_=metadata,
        status="validating",
        readiness_run_id=None,
        is_readiness_test=False,
    )
    try:
        session.add(intent)
        session.flush()
    except IntegrityError as error:
        session.rollback()
        is_client = is_expected_unique_violation(
            error,
            constraint="uq_trade_intent_client",
            sqlite_columns=(
                "trade_intents.deployment_id",
                "trade_intents.client_intent_id",
            ),
        )
        is_key = is_expected_unique_violation(
            error,
            constraint="uq_trade_intent_idempotency",
            sqlite_columns=(
                "trade_intents.deployment_id",
                "trade_intents.idempotency_key",
            ),
        )
        if not (is_client or is_key):
            raise
        existing = (
            _client_intent_conflict(session, principal, request.client_intent_id)
            if is_client
            else _deployment_key_conflict(session, principal, key)
        )
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Trade intent identifier was already used",
            {
                "resource_type": "trade_intent",
                "resource_id": str(existing.id) if existing is not None else "",
            },
        ) from error
    return intent


def _rejection_details(decision: RiskDecision) -> dict[str, Any]:
    details: dict[str, Any] = {
        "reason_code": decision.reason_code,
        "message": decision.human_message,
        "limit_value": (
            qs(decision.limit_value) if decision.limit_value is not None else None
        ),
        "requested_value": (
            qs(decision.requested_value)
            if decision.requested_value is not None
            else None
        ),
    }
    return details


def _run_state_transition(
    session: Session, context: RiskContext, decision: RiskDecision
) -> None:
    """Flip durable risk state after the breach that a rejection recorded.

    A ``DAILY_LOSS_LIMIT`` / ``DRAWDOWN_LIMIT`` rejection is not just a "no" for
    this one intent -- the vault has crossed a line and must enter close-only so
    the next intent is blocked before it is even evaluated. The transition is
    fired here, after the decision is durable, so the state row moves in the same
    commit as the rejection that justified it.
    """
    if decision.reason_code == RiskRejectionCode.DAILY_LOSS_LIMIT.value:
        on_daily_loss_breached(session, context)
    elif decision.reason_code == RiskRejectionCode.DRAWDOWN_LIMIT.value:
        on_drawdown_breached(session, context)


def _execute(
    session: Session,
    vault,
    request: TradeIntentRequest,
    intent: TradeIntent,
    plan: IntentPlan,
    context: RiskContext,
) -> OrderResult:
    """Submit the approved plan through the vault's execution adapter.

    A ``close`` goes through ``close_position`` -- the safe entry point that
    reads the size *and* direction from the open position row, never from the
    intent -- with ``quantity=None`` so it flattens whatever is held. Everything
    else is an ordinary ``submit_order`` of the sized quantity. The adapter is
    handed ``context.market`` as its book and never fetches data of its own.
    """
    adapter = adapter_for(session, vault)
    book = context.market
    if request.action == "close":
        return adapter.close_position(
            vault.id,
            request.market,
            intent=intent,
            book=book,
            quantity=None,
        )
    return adapter.submit_order(
        OrderRequest(
            intent=intent,
            book=book,
            quantity=plan.quantity,
            venue="",
            client_order_id=intent.client_intent_id,
        )
    )


def _emit_execution_events(
    session: Session,
    principal: RuntimePrincipal,
    intent: TradeIntent,
    order_result: OrderResult,
    *,
    had_open_position: bool,
    request_id: str,
) -> None:
    """Emit the order / fill / position events one execution outcome produced."""
    order = session.get(Order, order_result.order_id)
    events.emit_order_submitted(session, principal, order, request_id=request_id)

    if q(order_result.filled_quantity) <= 0:
        return

    events.emit_order_fill(
        session,
        principal,
        order,
        request_id=request_id,
        partial=order_result.status != "filled",
    )

    position = session.exec(
        select(Position).where(
            Position.vault_id == order_result.vault_id,
            Position.market == order_result.market,
        )
    ).one_or_none()
    if position is None:
        return
    if position.status == "closed":
        kind = "closed"
    elif not had_open_position:
        kind = "opened"
    else:
        kind = "changed"
    events.emit_position_event(session, principal, position, request_id=request_id, kind=kind)


def submit_trade_intent(
    session: Session,
    principal: RuntimePrincipal,
    request: TradeIntentRequest,
    key: str,
    *,
    request_id: str,
) -> TradeIntentOut:
    """Run a live (non-readiness) trade intent end to end and return its result.

    Approval returns a :class:`TradeIntentOut` and commits. A risk rejection
    persists the intent and its decision, commits, and raises a ``422`` carrying
    the stable ``reason_code`` and the limit / requested values. An execution
    failure after approval records a terminal ``failed`` intent and raises
    ``502``. An infrastructure failure before a decision exists rolls everything
    back and raises with nothing durable written.
    """
    payload = request.model_dump(mode="json")

    # 1. A live claim short-circuits here before any work or any new row.
    preclassify_idempotency(
        session, "runtime", str(principal.credential_id), ENDPOINT, key, payload
    )

    # The deployment-scoped duplicate pre-checks mirror the structural path so a
    # reused client-intent id or idempotency key is a clean 409 before the claim.
    existing_client = _client_intent_conflict(
        session, principal, request.client_intent_id
    )
    if existing_client is not None:
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Client intent identifier was already used",
            {"resource_type": "trade_intent", "resource_id": str(existing_client.id)},
        )
    existing_key = _deployment_key_conflict(session, principal, key)
    if existing_key is not None:
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Idempotency key was already used for this deployment",
            {"resource_type": "trade_intent", "resource_id": str(existing_key.id)},
        )

    # 2. Bounded payload and the restricted_live environment gate, both before
    # the durable claim so a rejected request leaves no processing row behind.
    _require_payload_size(request, settings.runtime_decision_max_bytes, "trade intent")
    vault = _restricted_live_vault(session, principal)

    # 3. Claim idempotency durably (savepoint discipline lives in the helper).
    claim = claim_idempotency(
        session, "runtime", str(principal.credential_id), ENDPOINT, key, payload
    )

    # 4. Persist the intent as validating and record that it was received.
    intent = _persist_intent(session, principal, request, key, vault.id)
    events.emit_intent_received(session, principal, intent, request_id=request_id)

    # 5. Risk context -> plan -> ordered evaluation -> the one decision.
    try:
        context = load_risk_context(session, _engine_principal(principal), request)
    except V1Error:
        # No decision was made: nothing about this intent is a recorded fact, so
        # the whole transaction (claim, intent, received event) is discarded.
        session.rollback()
        raise

    plan = _build_plan(context, request)
    evaluation = _map_reserved_codes(evaluate(context, plan), context)
    try:
        decision = persist_decision(session, intent, evaluation)
    except DuplicateDecisionError:
        # Defensive: idempotency admits exactly one writer per key, so two
        # decisions for one intent should be unreachable. If it happens, unwind
        # and report a conflict rather than overwrite the winner's verdict.
        session.rollback()
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Trade intent is already being decided",
        )

    # 6. Rejection is durable: record it, fire any breach transition, commit.
    if not evaluation.approved:
        events.emit_risk_rejected(session, principal, intent, decision, request_id=request_id)
        _run_state_transition(session, context, decision)
        details = _rejection_details(decision)
        complete_idempotency(session, claim, 422, "trade_intent", str(intent.id), details)
        session.commit()
        raise V1Error(
            422,
            ErrorCode.RISK_REJECTED,
            decision.human_message or "Trade intent was rejected by the risk engine",
            details,
        )

    # 7. Approval: the decision is now durable; execution runs under a savepoint
    # so its failure can be recorded without discarding the decision.
    events.emit_risk_approved(session, principal, intent, decision, request_id=request_id)
    had_open_position = request.market in context.positions
    try:
        with session.begin_nested():
            order_result = _execute(session, vault, request, intent, plan, context)
            _emit_execution_events(
                session,
                principal,
                intent,
                order_result,
                had_open_position=had_open_position,
                request_id=request_id,
            )
            intent.status = "completed" if order_result.status == "filled" else "ordered"
            intent.processed_at = utcnow()
            session.add(intent)
            session.flush()
    except Exception as error:  # noqa: BLE001 - see partial-state note in module docstring
        # The savepoint rolled back the order / fill / position writes; the
        # decision (flushed before the savepoint) survives. Record a terminal
        # failure so the intent never rests at ``approved`` with no outcome.
        reason = error.message if isinstance(error, V1Error) else str(error)
        intent.status = "failed"
        intent.processed_at = utcnow()
        session.add(intent)
        events.emit_execution_failed(
            session, principal, intent, request_id=request_id, reason=reason[:512]
        )
        body = {
            "error": {
                "status": 502,
                "code": ErrorCode.EXECUTION_FAILED.value,
                "message": "Execution failed after risk approval",
            }
        }
        complete_idempotency(session, claim, 502, "trade_intent", str(intent.id), body)
        session.commit()
        raise V1Error(
            502,
            ErrorCode.EXECUTION_FAILED,
            "Execution failed after the intent was approved",
            {"trade_intent_id": intent.id},
        ) from error

    # 8. Complete idempotency with the final body and commit once.
    body = {
        "status": intent.status,
        "order_id": order_result.order_id,
        "order_status": order_result.status,
    }
    complete_idempotency(session, claim, 201, "trade_intent", str(intent.id), body)
    session.commit()
    return _trade_intent_out(session, intent)


def _decision_out(decision: RiskDecision) -> RiskDecisionOut:
    return RiskDecisionOut(
        decision=cast(Any, decision.decision),
        reason_code=decision.reason_code,
        message=decision.human_message,
        limit_value=(
            qs(decision.limit_value) if decision.limit_value is not None else None
        ),
        requested_value=(
            qs(decision.requested_value)
            if decision.requested_value is not None
            else None
        ),
        evaluated_at=decision.created_at,
    )


def _order_for_intent(session: Session, intent_id: int) -> Order | None:
    return session.exec(
        select(Order).where(Order.trade_intent_id == intent_id).order_by(Order.id.desc())
    ).first()


def _trade_intent_out(session: Session, intent: TradeIntent) -> TradeIntentOut:
    decision = None
    if intent.risk_decision_id is not None:
        decision = session.get(RiskDecision, intent.risk_decision_id)
    if decision is None:
        decision = session.exec(
            select(RiskDecision).where(RiskDecision.trade_intent_id == intent.id)
        ).one_or_none()
    order = _order_for_intent(session, intent.id)
    return TradeIntentOut(
        id=intent.id,
        client_intent_id=intent.client_intent_id,
        status=intent.status,
        action=intent.action,
        side=intent.side,
        market=intent.market,
        # An intent that never reached a decision (a structural/readiness intent
        # read via GET) reports honestly as ``null`` rather than a synthesized
        # "rejected" shape.
        risk_decision=_decision_out(decision) if decision is not None else None,
        order_id=order.id if order is not None else None,
        order_status=order.status if order is not None else None,
        created_at=intent.created_at,
    )


def _order_out(order: Order) -> OrderOut:
    return OrderOut(
        id=order.id,
        trade_intent_id=order.trade_intent_id,
        vault_id=order.vault_id,
        execution_mode=order.execution_mode,
        venue=order.venue,
        market=order.market,
        side=order.side,
        action=order.action,
        order_type=order.order_type,
        time_in_force=order.time_in_force,
        reduce_only=order.reduce_only,
        status=order.status,
        quantity=qs(order.quantity),
        filled_quantity=qs(order.filled_quantity),
        remaining_quantity=qs(order.remaining_quantity),
        notional=qs(order.notional),
        limit_price=qs(order.limit_price) if order.limit_price is not None else None,
        average_fill_price=(
            qs(order.average_fill_price) if order.average_fill_price is not None else None
        ),
        fees_paid=qs(order.fees_paid),
        rejection_code=order.rejection_code,
        submitted_at=order.submitted_at,
        updated_at=order.updated_at,
    )


def get_trade_intent(
    session: Session, principal: RuntimePrincipal, intent_id: int
) -> TradeIntentOut:
    """Read one trade intent, scoped to the caller's deployment.

    Another tenant's intent id is a ``404``, never a ``403``: a ``403`` would
    confirm the row exists and leak that a given id belongs to someone.
    """
    intent = session.get(TradeIntent, intent_id)
    if intent is None or intent.deployment_id != principal.deployment_id:
        raise V1Error(404, ErrorCode.VALIDATION_ERROR, "Trade intent was not found")
    return _trade_intent_out(session, intent)


def get_order(
    session: Session, principal: RuntimePrincipal, order_id: int
) -> OrderOut:
    """Read one order, scoped to the caller's deployment via its intent.

    ``orders`` carries no ``deployment_id`` of its own, so scoping goes through
    the owning trade intent. A miss -- absent or another tenant's -- is a ``404``.
    """
    order = session.get(Order, order_id)
    if order is None:
        raise V1Error(404, ErrorCode.VALIDATION_ERROR, "Order was not found")
    intent = session.get(TradeIntent, order.trade_intent_id)
    if intent is None or intent.deployment_id != principal.deployment_id:
        raise V1Error(404, ErrorCode.VALIDATION_ERROR, "Order was not found")
    return _order_out(order)


__all__ = [
    "submit_trade_intent",
    "get_trade_intent",
    "get_order",
]
