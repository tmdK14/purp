"""20 USDG agent-creation-fee saga (Plan 4).

Immutable, idempotent saga:
  FEE_INTENT -> USER_AUTHORIZED -> SETTLEMENT_VERIFIED -> RESOURCES_PROVISIONED
  -> CREDENTIAL_REQUESTED -> FEE_FINALIZED

Rules:
- The fee is exactly 20 USDG (20_000_000 base units) — enforced by the DB CHECK.
- Settling the fee does NOT imply the agent is live-ready: the signer policy
  stays disabled until every Plan 3 gate passes; this saga never activates it.
- Failure after payment: idempotent retry never double-charges; partial
  resources are disabled; an automatic refund is issued only when the approved
  payment path supports it, otherwise an immutable REFUND_OWED obligation is
  created (an unpaid obligation is never described as a completed refund).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlmodel import Session, select

from app.trading.models.fees import CreationFeeEvent, RefundObligation

CREATION_FEE_BASE_UNITS = 20_000_000

_STEP_ORDER = (
    "FEE_INTENT", "USER_AUTHORIZED", "SETTLEMENT_VERIFIED", "RESOURCES_PROVISIONED",
    "CREDENTIAL_REQUESTED", "FEE_FINALIZED",
)


class CreationFeeError(ValueError):
    pass


def _record_step(
    session: Session,
    *,
    fee_intent_id: str,
    environment: str,
    user_id: int,
    step: str,
    live_agent_id: Optional[int] = None,
    tx_hash: Optional[str] = None,
    detail: Optional[str] = None,
    now: datetime,
) -> CreationFeeEvent:
    # Idempotent: (fee_intent_id, step) is unique; return the existing row.
    existing = session.exec(
        select(CreationFeeEvent).where(
            CreationFeeEvent.fee_intent_id == fee_intent_id,
            CreationFeeEvent.step == step,
        )
    ).first()
    if existing is not None:
        return existing
    ev = CreationFeeEvent(
        fee_intent_id=fee_intent_id, environment=environment, user_id=user_id,
        live_agent_id=live_agent_id, step=step,
        amount_base_units=CREATION_FEE_BASE_UNITS, tx_hash=tx_hash, detail=detail,
        created_at=now,
    )
    session.add(ev)
    session.commit()
    session.refresh(ev)
    return ev


def open_fee_intent(session, *, fee_intent_id, environment, user_id, now) -> CreationFeeEvent:
    return _record_step(
        session, fee_intent_id=fee_intent_id, environment=environment,
        user_id=user_id, step="FEE_INTENT", now=now,
    )


def advance_step(session, *, fee_intent_id, environment, user_id, step, now,
                 live_agent_id=None, tx_hash=None, detail=None) -> CreationFeeEvent:
    if step not in _STEP_ORDER:
        raise CreationFeeError(f"unknown creation-fee step {step!r}")
    return _record_step(
        session, fee_intent_id=fee_intent_id, environment=environment, user_id=user_id,
        step=step, live_agent_id=live_agent_id, tx_hash=tx_hash, detail=detail, now=now,
    )


def fail_after_payment(
    session: Session,
    *,
    fee_intent_id: str,
    environment: str,
    user_id: int,
    reason: str,
    auto_refund_supported: bool,
    refund_tx_hash: Optional[str] = None,
    now: datetime,
) -> RefundObligation:
    """Record the failure and either an automatic refund or an immutable
    REFUND_OWED obligation. Idempotent by obligation key."""
    _record_step(
        session, fee_intent_id=fee_intent_id, environment=environment,
        user_id=user_id, step="FAILED", detail=reason, now=now,
    )
    obligation_key = f"creation_fee_refund:{environment}:{fee_intent_id}"
    existing = session.exec(
        select(RefundObligation).where(RefundObligation.obligation_key == obligation_key)
    ).first()
    if existing is not None:
        return existing
    if auto_refund_supported and refund_tx_hash:
        status, tx = "REFUNDED", refund_tx_hash
    else:
        # An unpaid obligation is NEVER described as a completed refund.
        status, tx = "REFUND_OWED", None
    ob = RefundObligation(
        obligation_key=obligation_key, environment=environment, user_id=user_id,
        fee_intent_id=fee_intent_id, amount_base_units=CREATION_FEE_BASE_UNITS,
        reason=reason, status=status, refund_tx_hash=tx, created_at=now, updated_at=now,
    )
    session.add(ob)
    _record_step(
        session, fee_intent_id=fee_intent_id, environment=environment,
        user_id=user_id, step="REFUND_OWED" if status == "REFUND_OWED" else "FAILED",
        detail=f"refund status={status}", now=now,
    )
    session.commit()
    session.refresh(ob)
    return ob
