"""Funding / creation-fee / refund / withdrawal-readiness routes for ``/v1/live``
(Plan 5).

Agent-scoped routes authorize through :func:`live_agent_context` (shared authz +
authoritative subaccount from the binding). Reads are plain ``GET``s with no
idempotency; every state-changing command carries an ``Idempotency-Key`` and runs
through :func:`run_idempotent` so both the HTTP record and each domain service's
own authoritative internal key are always in force.

Truthfulness invariants enforced here:
- a deposit is never reported ``settled`` unless its state is exactly ``SETTLED``;
- fee settlement alone never implies live readiness (``live_ready`` is always
  ``False`` on this surface);
- an owed refund is never labelled a completed refund.
Responses are projection schemas only — never ORM rows, secrets, or internal
tokens. Cross-agent intent/fee access resolves to ``AGENT_NOT_FOUND``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlmodel import select

from app.trading.fees.creation_fee import (
    CreationFeeError,
    advance_step,
    open_fee_intent,
)
from app.trading.funding.withdrawal_readiness import (
    WithdrawalReadinessInput,
    evaluate_withdrawal_readiness,
)
from app.trading.models.fees import CreationFeeEvent, FeeEvent, RefundObligation
from app.trading.models.funding import (
    ChainTransaction,
    DepositIntent,
    DepositReconciliation,
)
from app.v1.live import schemas as S
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent
from app.v1.money import qs

router = APIRouter(prefix="/v1/live", tags=["live-funding"])

CREATION_FEE_BASE_UNITS = 20_000_000

# Deposit states from which a client-observed tx may still be tracked.
_TRACKABLE_STATES = frozenset({"CREATED", "AWAITING_WALLET", "USER_SIGNED", "SUBMITTED"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Local projection schemas (NEW models live here, never in schemas.py)
# --------------------------------------------------------------------------- #
class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LiveFundingIntentSummaryOut(_Out):
    id: int
    state: str
    amount: str
    amount_base_units: int
    environment: str
    expires_at: datetime
    tx_hash: Optional[str] = None


class LiveFundingReconciliationOut(_Out):
    id: int
    outcome: str
    reconciliation_ref: str
    created_at: datetime


class LiveRefundObligationOut(_Out):
    obligation_key: str
    amount_base_units: int
    reason: str
    status: str  # REFUND_OWED | REFUNDED | MANUAL_REVIEW — never conflated
    refund_tx_hash: Optional[str] = None


# --------------------------------------------------------------------------- #
# Command request bodies (state-changing; all require Idempotency-Key)
# --------------------------------------------------------------------------- #
class LiveFundingTrackIn(_Out):
    tx_hash: str


class LiveFundingCreationFeeOpenIn(_Out):
    fee_intent_id: str


class LiveFundingCreationFeeTrackIn(_Out):
    fee_intent_id: str
    step: str
    tx_hash: Optional[str] = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _load_owned_intent(ctx: LiveAgentContext, intent_id: int) -> DepositIntent:
    """Load a deposit intent, or raise AGENT_NOT_FOUND if it is missing or belongs
    to a different agent (cross-agent access is indistinguishable from absent)."""
    intent = ctx.session.get(DepositIntent, intent_id)
    if intent is None or intent.live_agent_id != ctx.live_agent.id:
        raise LiveApiError(LiveErrorCode.AGENT_NOT_FOUND, "deposit intent not found")
    return intent


# --------------------------------------------------------------------------- #
# 1. List funding intents
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/funding/intents",
    response_model=list[LiveFundingIntentSummaryOut],
)
def list_funding_intents(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> list[LiveFundingIntentSummaryOut]:
    rows = ctx.session.exec(
        select(DepositIntent).where(DepositIntent.live_agent_id == ctx.live_agent.id)
    ).all()
    return [
        LiveFundingIntentSummaryOut(
            id=r.id,
            state=r.state,
            amount=qs(r.amount),
            amount_base_units=r.amount_base_units,
            environment=r.environment,
            expires_at=r.expires_at,
            tx_hash=r.tx_hash,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 2. Deposit settlement status (never "settled" unless state == SETTLED)
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/funding/intents/{intent_id}",
    response_model=S.LiveDepositStatusOut,
)
def deposit_status(
    intent_id: int,
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> S.LiveDepositStatusOut:
    try:
        intent = _load_owned_intent(ctx, intent_id)
    except LiveApiError as e:
        raise to_http_exception(e)
    return S.LiveDepositStatusOut(
        intent_id=intent.id,
        state=intent.state,
        tx_hash=intent.tx_hash,
        settled=(intent.state == "SETTLED"),
        unmet_condition=None,
    )


# --------------------------------------------------------------------------- #
# 3. Track an observed deposit transaction (idempotent command)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/funding/intents/{intent_id}/track")
def track_deposit(
    intent_id: int,
    body: LiveFundingTrackIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        intent = _load_owned_intent(ctx, intent_id)

        def execute() -> CommandResult:
            if intent.state not in _TRACKABLE_STATES:
                raise LiveApiError(
                    LiveErrorCode.INVALID_STATE_TRANSITION,
                    "deposit intent is no longer trackable",
                )
            # A different tx already bound to this intent is a hard conflict; a
            # replay of the SAME tx is accepted (and de-duplicated).
            if intent.tx_hash is not None and intent.tx_hash != body.tx_hash:
                raise LiveApiError(LiveErrorCode.DEPOSIT_CONFLICT)
            intent.tx_hash = body.tx_hash
            intent.updated_at = _now()
            ctx.session.add(intent)
            existing_ct = ctx.session.exec(
                select(ChainTransaction).where(
                    ChainTransaction.environment == intent.environment,
                    ChainTransaction.tx_hash == body.tx_hash,
                )
            ).first()
            if existing_ct is None:
                ctx.session.add(
                    ChainTransaction(
                        environment=intent.environment,
                        chain_id=intent.chain_id,
                        tx_hash=body.tx_hash,
                        deposit_intent_id=intent.id,
                        observed_at=_now(),
                        updated_at=_now(),
                    )
                )
            ctx.session.commit()
            ref = f"deposit_intent:{intent.id}:track"
            return CommandResult(
                status=200,
                body={"intent_id": intent.id, "tx_hash": body.tx_hash, "state": intent.state},
                domain_key=ref,
                operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="track_deposit", key=key,
            payload={"intent_id": intent_id, **body.model_dump()}, execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# 4. Cancel a deposit intent (CREATED -> EXPIRED; idempotent command)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/funding/intents/{intent_id}/cancel")
def cancel_deposit(
    intent_id: int,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        intent = _load_owned_intent(ctx, intent_id)

        def execute() -> CommandResult:
            if intent.state == "CREATED":
                intent.state = "EXPIRED"
                intent.updated_at = _now()
                ctx.session.add(intent)
                ctx.session.commit()
            elif intent.state == "EXPIRED":
                raise LiveApiError(LiveErrorCode.DEPOSIT_INTENT_EXPIRED)
            else:
                raise LiveApiError(
                    LiveErrorCode.INVALID_STATE_TRANSITION,
                    "deposit intent cannot be cancelled from its current state",
                )
            ref = f"deposit_intent:{intent.id}:cancel"
            return CommandResult(
                status=200,
                body={"intent_id": intent.id, "state": intent.state},
                domain_key=ref,
                operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="cancel_deposit", key=key,
            payload={"intent_id": intent_id}, execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# 5. Deposit reconciliation facts
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/funding/reconciliation",
    response_model=list[LiveFundingReconciliationOut],
)
def funding_reconciliation(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> list[LiveFundingReconciliationOut]:
    rows = ctx.session.exec(
        select(DepositReconciliation).where(
            DepositReconciliation.live_agent_id == ctx.live_agent.id
        )
    ).all()
    return [
        LiveFundingReconciliationOut(
            id=r.id,
            outcome=r.outcome,
            reconciliation_ref=r.reconciliation_ref,
            created_at=r.created_at,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 6. Creation-fee status (fee settlement never implies live readiness)
# --------------------------------------------------------------------------- #
@router.get("/agents/{agent_id}/creation-fee", response_model=S.LiveCreationFeeOut)
def creation_fee_status(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> S.LiveCreationFeeOut:
    env = ctx.live_agent.environment
    # The saga events are keyed by (fee_intent_id, user, environment); open_fee_intent
    # does not bind the agent id, so we scope by the authorized owner + environment
    # and take the most recent step event.
    events = ctx.session.exec(
        select(CreationFeeEvent).where(
            CreationFeeEvent.live_agent_id == ctx.live_agent.id,
            CreationFeeEvent.environment == env,
        )
    ).all()
    if not events:
        return S.LiveCreationFeeOut(
            fee_intent_id="", environment=env,
            amount_base_units=CREATION_FEE_BASE_UNITS, latest_step="NONE",
            refund_owed=False, refunded=False, live_ready=False,
        )
    latest = max(events, key=lambda e: (e.created_at, e.id))
    refund = ctx.session.exec(
        select(RefundObligation).where(
            RefundObligation.live_agent_id == ctx.live_agent.id,
            RefundObligation.environment == env,
            RefundObligation.fee_intent_id == latest.fee_intent_id,
        )
    ).first()
    return S.LiveCreationFeeOut(
        fee_intent_id=latest.fee_intent_id,
        environment=env,
        amount_base_units=CREATION_FEE_BASE_UNITS,
        latest_step=latest.step,
        refund_owed=(refund is not None and refund.status == "REFUND_OWED"),
        refunded=(refund is not None and refund.status == "REFUNDED"),
        live_ready=False,  # fee settlement alone never makes an agent live-ready
    )


# --------------------------------------------------------------------------- #
# 7. Open a creation-fee intent (idempotent command)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/creation-fee", status_code=201)
def open_creation_fee(
    body: LiveFundingCreationFeeOpenIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            try:
                ev = open_fee_intent(
                    ctx.session, fee_intent_id=body.fee_intent_id,
                    environment=ctx.live_agent.environment, user_id=ctx.user_id,
                    live_agent_id=ctx.live_agent.id, now=_now(),
                )
            except CreationFeeError as err:
                raise LiveApiError(LiveErrorCode.VALIDATION_ERROR, str(err)) from err
            ref = f"creation_fee:{ev.fee_intent_id}:{ev.step}"
            return CommandResult(
                status=201,
                body={"fee_intent_id": ev.fee_intent_id, "latest_step": ev.step},
                domain_key=ref, operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="open_creation_fee", key=key,
            payload=body.model_dump(), execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# 8. Advance the creation-fee saga (idempotent command)
# --------------------------------------------------------------------------- #
@router.post("/agents/{agent_id}/creation-fee/track")
def track_creation_fee(
    body: LiveFundingCreationFeeTrackIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
):
    try:
        def execute() -> CommandResult:
            try:
                ev = advance_step(
                    ctx.session, fee_intent_id=body.fee_intent_id,
                    environment=ctx.live_agent.environment, user_id=ctx.user_id,
                    live_agent_id=ctx.live_agent.id, step=body.step, now=_now(),
                    tx_hash=body.tx_hash,
                )
            except CreationFeeError as err:
                raise LiveApiError(LiveErrorCode.VALIDATION_ERROR, str(err)) from err
            ref = f"creation_fee:{ev.fee_intent_id}:{ev.step}"
            return CommandResult(
                status=200,
                body={"fee_intent_id": ev.fee_intent_id, "latest_step": ev.step},
                domain_key=ref, operation_reference=ref,
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="track_creation_fee", key=key,
            payload=body.model_dump(), execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
        return data
    except LiveApiError as e:
        raise to_http_exception(e)


# --------------------------------------------------------------------------- #
# 9. Refund obligations (owed is never conflated with refunded)
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/refund-obligations",
    response_model=list[LiveRefundObligationOut],
)
def refund_obligations(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> list[LiveRefundObligationOut]:
    rows = ctx.session.exec(
        select(RefundObligation).where(
            RefundObligation.live_agent_id == ctx.live_agent.id,
            RefundObligation.environment == ctx.live_agent.environment,
        )
    ).all()
    return [
        LiveRefundObligationOut(
            obligation_key=r.obligation_key,
            amount_base_units=r.amount_base_units,
            reason=r.reason,
            status=r.status,
            refund_tx_hash=r.refund_tx_hash,
        )
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 10. Withdrawal readiness (typed, per-condition; conservative inputs)
# --------------------------------------------------------------------------- #
@router.get(
    "/agents/{agent_id}/withdrawal-readiness",
    response_model=S.LiveWithdrawalReadinessOut,
)
def withdrawal_readiness(
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> S.LiveWithdrawalReadinessOut:
    env = ctx.live_agent.environment
    owed = ctx.session.exec(
        select(RefundObligation).where(
            RefundObligation.live_agent_id == ctx.live_agent.id,
            RefundObligation.environment == env,
            RefundObligation.status == "REFUND_OWED",
        )
    ).first()
    accrued = ctx.session.exec(
        select(FeeEvent).where(
            FeeEvent.live_agent_id == ctx.live_agent.id,
            FeeEvent.obligation_state == "ACCRUED_UNPAID",
        )
    ).first()
    has_unresolved_fee = owed is not None or accrued is not None

    inp = WithdrawalReadinessInput(
        agent_halted=(ctx.live_agent.state == "HALTED"),
        position_flat=False,
        no_active_orders=False,
        no_unknown_orders=False,
        reconciliation_clean_recent=False,
        signer_policy_disabled=False,
        no_emergency_exit_in_progress=False,
        no_unresolved_incident=False,
        ownership_correct=True,  # authorized through the ownership binding
        eligibility_permits_withdrawal=False,
        has_unresolved_fee_obligation=has_unresolved_fee,
    )
    result = evaluate_withdrawal_readiness(inp)
    return S.LiveWithdrawalReadinessOut(
        ready=result.ready,
        requires_manual_review=result.requires_manual_review,
        conditions=[
            S.LiveWithdrawalConditionOut(
                condition_code=r.condition_code,
                ok=r.ok,
                current_value=r.current_value,
                required_value=r.required_value,
                manual_review=r.manual_review,
            )
            for r in result.reasons
        ],
    )
