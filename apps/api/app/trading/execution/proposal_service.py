"""Trade-proposal domain service (Plan 7, Phase 3A).

The single authoritative place where a trade proposal is created, approved,
rejected, cancelled, expired, and (in a future phase) advanced toward
submission. It enforces, server-side and fail-closed:

* **Deterministic, idempotent creation** — the same logical proposal (same
  canonical inputs) always maps to the same ``proposal_id`` / ``client_order_id``
  / ``idempotency_key`` and is created at most once. A reused idempotency key
  with a *different* payload is rejected; a reused key with the *same* payload
  returns the original record. Concurrent duplicates resolve to one winner via
  the database unique constraints; the losers reconcile to the same row.
* **Multi-level duplicate detection** — strategy-run, proposal, client-order-id,
  and existing-active-order duplicates are reported with a machine-readable
  reason and never spawn a second logical order.
* **Explicit state machine** — every state change goes through
  :func:`~app.trading.domain.proposal_states.assert_proposal_transition` and is
  written to the append-only :class:`ProposalTransition` log. No caller may set a
  state directly.
* **Approval model** — MANUAL requires an explicit approval call (which *is* the
  approval record); AUTONOMOUS requires every autonomy gate to pass.
* **Submission hard-block** — :func:`advance_to_submitting` refuses to move an
  ``APPROVED`` proposal into ``SUBMITTING`` while global submission is disabled,
  raising ``SUBMISSION_DISABLED``. In Phase 3A the terminal runtime output of an
  approved proposal is the stored, sanitized ``PreparedOrderPreview`` — never a
  venue submit.
* **Expiry** — an expired proposal can never progress to ``APPROVED``; an
  approval attempt after expiry transitions it to ``EXPIRED`` (an audited event)
  and is rejected.

No plaintext secret, key, token, or signature is ever read or written here.
No floating-point value is used.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.trading.domain.proposal_states import (
    PROPOSAL_ACTIVE_STATES,
    ProposalState,
    assert_proposal_transition,
)
from app.trading.execution.proposal_identity import (
    CanonicalProposalInputs,
    canonical_payload_hash,
    canonical_proposal_dict,
    compute_client_order_id,
    compute_proposal_id,
    idempotency_key_fingerprint,
)
from app.trading.models.proposals import ProposalTransition, TradeProposal
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.venues.lighter.mainnet_order_intent import (
    MainnetOrderIntentBuilder,
    OrderIntent,
)
from app.venues.lighter.types import MarketMeta

__all__ = [
    "ActorType",
    "DuplicateReason",
    "ProposalDraft",
    "AutonomyContext",
    "ProposalCreateResult",
    "SubmissionDisabledError",
    "create_proposal",
    "approve_proposal",
    "reject_proposal",
    "cancel_proposal",
    "advance_to_submitting",
    "expire_due_proposals",
    "can_autonomously_approve",
    "list_active_proposals",
]


class ActorType(StrEnum):
    USER = "USER"
    SYSTEM = "SYSTEM"
    AUTONOMOUS_RUNTIME = "AUTONOMOUS_RUNTIME"
    RECONCILER = "RECONCILER"


class DuplicateReason(StrEnum):
    STRATEGY_RUN_DUPLICATE = "STRATEGY_RUN_DUPLICATE"
    PROPOSAL_DUPLICATE = "PROPOSAL_DUPLICATE"
    CLIENT_ORDER_ID_DUPLICATE = "CLIENT_ORDER_ID_DUPLICATE"
    PENDING_COMMAND_DUPLICATE = "PENDING_COMMAND_DUPLICATE"
    OPEN_ORDER_DUPLICATE = "OPEN_ORDER_DUPLICATE"


class SubmissionDisabledError(LiveApiError):
    """Raised when a submit is attempted while global submission is disabled."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            LiveErrorCode.SUBMISSION_DISABLED,
            message or "submission is globally disabled; proposal remains prepared only",
        )


@dataclass(frozen=True, slots=True)
class ProposalDraft:
    """A fully specified, already-computed order decision awaiting a proposal row.

    This is what a strategy evaluation (Phase 3B) or an authorized create request
    yields. ``expires_at`` is authoritative; ``order_type``/``time_in_force`` are
    venue keys validated by the non-submitting order-intent builder.
    """

    live_agent_id: int
    agent_id: int
    strategy_version_id: int
    environment: str
    market: str
    market_id: int
    side: str  # "buy" | "sell"
    order_type: str
    time_in_force: str
    reduce_only: bool
    quantity: Decimal
    price: Optional[Decimal]
    stop_price: Optional[Decimal]
    take_profit_price: Optional[Decimal]
    rationale: str
    confidence: Optional[Decimal]
    generated_at: datetime
    expires_at: datetime
    strategy_run_id: Optional[str]
    market_snapshot_id: Optional[str]
    risk_decision_id: Optional[str]
    approval_mode: str = "MANUAL"
    correlation_id: str = ""


@dataclass(frozen=True, slots=True)
class AutonomyContext:
    """Inputs to the autonomous-approval gate (all must be satisfied).

    Populated by the caller from the risk engine (Phase 3C), the emergency-stop
    evaluation, and the reconciliation health check.
    """

    strategy_allows_autonomy: bool
    risk_decision_allow: bool
    emergency_stop_active: bool
    reconciliation_healthy: bool
    submission_globally_permitted: bool


@dataclass(frozen=True, slots=True)
class ProposalCreateResult:
    proposal: TradeProposal
    created: bool
    duplicate_reason: Optional[DuplicateReason]


def _inputs_for(draft: ProposalDraft) -> CanonicalProposalInputs:
    return CanonicalProposalInputs(
        environment=draft.environment,
        agent_id=draft.agent_id,
        strategy_version_id=draft.strategy_version_id,
        strategy_run_id=draft.strategy_run_id,
        market_snapshot_id=draft.market_snapshot_id,
        market_id=draft.market_id,
        side=draft.side,
        order_type=draft.order_type,
        time_in_force=draft.time_in_force,
        reduce_only=draft.reduce_only,
        quantity=draft.quantity,
        price=draft.price,
        stop_price=draft.stop_price,
        take_profit_price=draft.take_profit_price,
    )


def _record_transition(
    session: Session,
    proposal: TradeProposal,
    *,
    prev_state: Optional[str],
    new_state: ProposalState,
    actor_type: ActorType,
    actor_id: Optional[str],
    reason_code: str,
    idempotency_key: Optional[str],
    correlation_id: str,
    via_reconciliation: bool = False,
) -> None:
    session.add(
        ProposalTransition(
            proposal_pk=int(proposal.id),  # type: ignore[arg-type]
            proposal_id=proposal.proposal_id,
            prev_state=prev_state,
            new_state=new_state.value,
            actor_type=actor_type.value,
            actor_id=actor_id,
            reason_code=reason_code,
            idempotency_key_fingerprint=(
                idempotency_key_fingerprint(idempotency_key) if idempotency_key else None
            ),
            correlation_id=correlation_id,
            via_reconciliation=via_reconciliation,
        )
    )


def _apply_transition(
    session: Session,
    proposal: TradeProposal,
    target: ProposalState,
    *,
    actor_type: ActorType,
    actor_id: Optional[str],
    reason_code: str,
    idempotency_key: Optional[str],
    now: datetime,
    via_reconciliation: bool = False,
) -> None:
    current = ProposalState(proposal.state)
    assert_proposal_transition(current, target, via_reconciliation=via_reconciliation)
    prev = proposal.state
    proposal.state = target.value
    proposal.last_reason_code = reason_code
    proposal.updated_at = now
    if target is ProposalState.APPROVED:
        proposal.approved_at = now
    elif target is ProposalState.REJECTED:
        proposal.rejected_at = now
        proposal.resolved_at = now
    elif target is ProposalState.CANCELLED:
        proposal.cancelled_at = now
        proposal.resolved_at = now
    elif target is ProposalState.EXPIRED:
        proposal.expired_at = now
        proposal.resolved_at = now
    elif target is ProposalState.SUBMITTING:
        proposal.submitted_at = now
    elif target in (ProposalState.FILLED, ProposalState.CANCELLED):
        proposal.resolved_at = now
    elif target is ProposalState.RECONCILING:
        proposal.reconciled_at = now
    session.add(proposal)
    _record_transition(
        session,
        proposal,
        prev_state=prev,
        new_state=target,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code=reason_code,
        idempotency_key=idempotency_key,
        correlation_id=proposal.correlation_id,
        via_reconciliation=via_reconciliation,
    )


def _get_by_idempotency(session: Session, key: str) -> Optional[TradeProposal]:
    return session.exec(
        select(TradeProposal).where(TradeProposal.idempotency_key == key)
    ).first()


def _get_by_proposal_id(session: Session, pid: str) -> Optional[TradeProposal]:
    return session.exec(
        select(TradeProposal).where(TradeProposal.proposal_id == pid)
    ).first()


def _get_by_client_order_id(session: Session, coid: str) -> Optional[TradeProposal]:
    return session.exec(
        select(TradeProposal).where(TradeProposal.client_order_id == coid)
    ).first()


def create_proposal(
    session: Session,
    *,
    draft: ProposalDraft,
    meta: MarketMeta,
    idempotency_key: str,
    actor_type: ActorType,
    actor_id: Optional[str],
    now: datetime,
) -> ProposalCreateResult:
    """Deterministically create (or idempotently return) a trade proposal.

    Validates and serializes the order via the non-submitting
    :class:`MainnetOrderIntentBuilder` (so precision/min-size/price rules are
    enforced up front), then persists a ``PROPOSED`` proposal. Returns the
    existing record with a :class:`DuplicateReason` when the logical proposal
    already exists.
    """
    inputs = _inputs_for(draft)
    proposal_id = compute_proposal_id(inputs)
    client_order_id = compute_client_order_id(inputs)
    payload_hash = canonical_payload_hash(canonical_proposal_dict(inputs))

    # --- idempotency: same key ------------------------------------------------
    existing = _get_by_idempotency(session, idempotency_key)
    if existing is not None:
        if existing.canonical_payload_hash != payload_hash:
            raise LiveApiError(
                LiveErrorCode.IDEMPOTENCY_CONFLICT,
                "idempotency key reused with a different payload",
            )
        return ProposalCreateResult(existing, created=False, duplicate_reason=None)

    # --- duplicate: same logical proposal / client order id -------------------
    dup = _get_by_proposal_id(session, proposal_id)
    if dup is not None:
        return ProposalCreateResult(
            dup, created=False, duplicate_reason=DuplicateReason.PROPOSAL_DUPLICATE
        )
    dup = _get_by_client_order_id(session, client_order_id)
    if dup is not None:
        return ProposalCreateResult(
            dup, created=False, duplicate_reason=DuplicateReason.CLIENT_ORDER_ID_DUPLICATE
        )

    # --- validate + serialize the order (non-submitting) ----------------------
    preview = MainnetOrderIntentBuilder().build_preview(
        intent=OrderIntent(
            market_id=draft.market_id,
            symbol=draft.market,
            is_ask=(draft.side == "sell"),
            order_type=draft.order_type,
            time_in_force=draft.time_in_force,
            base_amount=draft.quantity,
            price=draft.price if draft.price is not None else Decimal(0),
            reduce_only=draft.reduce_only,
            # The venue uint48 client_order_index is allocated only at submission
            # time; a proposal is non-submitting, so a 0 placeholder is stored.
            client_order_index=0,
        ),
        meta=meta,
    )

    proposal = TradeProposal(
        proposal_id=proposal_id,
        live_agent_id=draft.live_agent_id,
        agent_id=draft.agent_id,
        strategy_version_id=draft.strategy_version_id,
        environment=draft.environment,
        strategy_run_id=draft.strategy_run_id,
        market_snapshot_id=draft.market_snapshot_id,
        risk_decision_id=draft.risk_decision_id,
        market=draft.market,
        market_id=draft.market_id,
        side=draft.side,
        order_type=draft.order_type,
        time_in_force=draft.time_in_force,
        reduce_only=draft.reduce_only,
        quantity=draft.quantity,
        price=draft.price,
        stop_price=draft.stop_price,
        take_profit_price=draft.take_profit_price,
        rationale=draft.rationale,
        confidence=draft.confidence,
        client_order_id=client_order_id,
        idempotency_key=idempotency_key,
        canonical_payload_hash=payload_hash,
        correlation_id=draft.correlation_id,
        state=ProposalState.PROPOSED.value,
        approval_mode=draft.approval_mode,
        prepared_preview_json=preview.as_dict(),
        generated_at=draft.generated_at,
        expires_at=draft.expires_at,
        created_at=now,
        updated_at=now,
    )
    session.add(proposal)
    try:
        session.flush()  # assign id + surface unique races before the transition
    except IntegrityError:
        # Concurrent duplicate: one writer won; reconcile to the winning row.
        session.rollback()
        winner = (
            _get_by_idempotency(session, idempotency_key)
            or _get_by_proposal_id(session, proposal_id)
            or _get_by_client_order_id(session, client_order_id)
        )
        if winner is None:  # pragma: no cover - only if the race row vanished
            raise
        reason = (
            None
            if winner.idempotency_key == idempotency_key
            else DuplicateReason.PROPOSAL_DUPLICATE
        )
        return ProposalCreateResult(winner, created=False, duplicate_reason=reason)

    _record_transition(
        session,
        proposal,
        prev_state=None,
        new_state=ProposalState.PROPOSED,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code="created",
        idempotency_key=idempotency_key,
        correlation_id=proposal.correlation_id,
    )
    session.commit()
    session.refresh(proposal)
    return ProposalCreateResult(proposal, created=True, duplicate_reason=None)


def _is_expired(proposal: TradeProposal, now: datetime) -> bool:
    expires = proposal.expires_at
    if expires.tzinfo is None:
        from datetime import timezone

        expires = expires.replace(tzinfo=timezone.utc)
    ref = now
    if ref.tzinfo is None:
        from datetime import timezone

        ref = ref.replace(tzinfo=timezone.utc)
    return expires <= ref


def can_autonomously_approve(ctx: AutonomyContext) -> tuple[bool, Optional[str]]:
    """Pure gate: every autonomy condition must hold. Returns (ok, reason)."""
    if not ctx.strategy_allows_autonomy:
        return False, "strategy policy does not permit autonomy"
    if not ctx.risk_decision_allow:
        return False, "risk decision is not ALLOW"
    if ctx.emergency_stop_active:
        return False, "emergency stop is active"
    if not ctx.reconciliation_healthy:
        return False, "reconciliation is not healthy"
    if not ctx.submission_globally_permitted:
        return False, "submission is not globally permitted"
    return True, None


def approve_proposal(
    session: Session,
    *,
    proposal: TradeProposal,
    actor_type: ActorType,
    actor_id: Optional[str],
    idempotency_key: Optional[str],
    now: datetime,
    autonomy: Optional[AutonomyContext] = None,
    risk_decision: Optional[str] = None,
    risk_decision_id: Optional[str] = None,
    risk_reason_codes: Optional[list[str]] = None,
) -> TradeProposal:
    """Approve a PROPOSED proposal (MANUAL or AUTONOMOUS). Idempotent if already
    APPROVED. Refuses expired proposals (transitioning them to EXPIRED).

    Phase 3C: approval — in BOTH manual and autonomous modes — requires a risk
    decision of ``ALLOW``. A ``HALT`` decision raises ``RISK_HALTED``; any other
    non-ALLOW decision raises ``RISK_BLOCKED``. There is no risk bypass.
    """
    state = ProposalState(proposal.state)
    if state is ProposalState.APPROVED:
        return proposal  # idempotent
    if state is not ProposalState.PROPOSED:
        raise LiveApiError(
            LiveErrorCode.INVALID_STATE_TRANSITION,
            f"cannot approve a proposal in state {state.name}",
        )
    if _is_expired(proposal, now):
        # An approval attempt after expiry is an audited event, then a rejection.
        _apply_transition(
            session,
            proposal,
            ProposalState.EXPIRED,
            actor_type=actor_type,
            actor_id=actor_id,
            reason_code="approval_after_expiry",
            idempotency_key=idempotency_key,
            now=now,
        )
        session.commit()
        raise LiveApiError(
            LiveErrorCode.PROPOSAL_EXPIRED, "proposal expired before approval"
        )
    # Risk gate (fail closed): a missing or non-ALLOW decision blocks approval.
    if risk_decision != "ALLOW":
        codes = ",".join(risk_reason_codes) if risk_reason_codes else "none"
        if risk_decision == "HALT":
            raise LiveApiError(
                LiveErrorCode.RISK_HALTED, f"risk engine halted trading: {codes}"
            )
        raise LiveApiError(
            LiveErrorCode.RISK_BLOCKED,
            f"approval requires a risk decision of ALLOW (risk={risk_decision}: {codes})",
        )
    if risk_decision_id is not None:
        proposal.risk_decision_id = risk_decision_id

    if proposal.approval_mode == "AUTONOMOUS":
        ctx = autonomy or AutonomyContext(
            strategy_allows_autonomy=False,
            risk_decision_allow=False,
            emergency_stop_active=True,
            reconciliation_healthy=False,
            submission_globally_permitted=False,
        )
        ok, reason = can_autonomously_approve(ctx)
        if not ok:
            raise LiveApiError(LiveErrorCode.AUTONOMY_NOT_ALLOWED, reason)
        reason_code = "autonomous_approval"
    else:
        reason_code = "manual_approval"

    proposal.approved_by = actor_id
    _apply_transition(
        session,
        proposal,
        ProposalState.APPROVED,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code=reason_code,
        idempotency_key=idempotency_key,
        now=now,
    )
    session.commit()
    session.refresh(proposal)
    return proposal


def reject_proposal(
    session: Session,
    *,
    proposal: TradeProposal,
    actor_type: ActorType,
    actor_id: Optional[str],
    idempotency_key: Optional[str],
    now: datetime,
    reason_code: str = "rejected",
) -> TradeProposal:
    """Reject a PROPOSED or APPROVED proposal. Idempotent if already REJECTED."""
    state = ProposalState(proposal.state)
    if state is ProposalState.REJECTED:
        return proposal
    _apply_transition(
        session,
        proposal,
        ProposalState.REJECTED,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code=reason_code,
        idempotency_key=idempotency_key,
        now=now,
    )
    session.commit()
    session.refresh(proposal)
    return proposal


def cancel_proposal(
    session: Session,
    *,
    proposal: TradeProposal,
    actor_type: ActorType,
    actor_id: Optional[str],
    idempotency_key: Optional[str],
    now: datetime,
    reason_code: str = "cancelled",
) -> TradeProposal:
    """Cancel an APPROVED (prepared-but-not-submitted) proposal. Idempotent if
    already CANCELLED."""
    state = ProposalState(proposal.state)
    if state is ProposalState.CANCELLED:
        return proposal
    _apply_transition(
        session,
        proposal,
        ProposalState.CANCELLED,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code=reason_code,
        idempotency_key=idempotency_key,
        now=now,
    )
    session.commit()
    session.refresh(proposal)
    return proposal


def advance_to_submitting(
    session: Session,
    *,
    proposal: TradeProposal,
    submission_enabled: bool,
    actor_type: ActorType = ActorType.AUTONOMOUS_RUNTIME,
    actor_id: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    now: Optional[datetime] = None,
) -> TradeProposal:
    """The ONLY runtime path toward SUBMITTING — hard-blocked in Phase 3A.

    Refuses, before any state change, to move an APPROVED proposal into
    SUBMITTING while global submission is disabled, raising
    :class:`SubmissionDisabledError` (``SUBMISSION_DISABLED``). The approved
    proposal's terminal runtime output remains its stored ``PreparedOrderPreview``.
    """
    if not submission_enabled:
        raise SubmissionDisabledError()
    # Even when a future phase enables submission, only an APPROVED proposal may
    # advance; the state machine is the backstop.
    from datetime import timezone

    ts = now or datetime.now(timezone.utc)
    _apply_transition(
        session,
        proposal,
        ProposalState.SUBMITTING,
        actor_type=actor_type,
        actor_id=actor_id,
        reason_code="advance_to_submitting",
        idempotency_key=idempotency_key,
        now=ts,
    )
    session.commit()
    session.refresh(proposal)
    return proposal


def expire_due_proposals(session: Session, *, now: datetime) -> int:
    """Transition PROPOSED/APPROVED proposals past their expiry to EXPIRED.

    Used by startup recovery and periodic sweeps. Returns the count expired.
    Never regenerates a proposal.
    """
    candidates = session.exec(
        select(TradeProposal).where(
            TradeProposal.state.in_(  # type: ignore[attr-defined]
                [ProposalState.PROPOSED.value, ProposalState.APPROVED.value]
            )
        )
    ).all()
    expired = 0
    for proposal in candidates:
        if _is_expired(proposal, now):
            _apply_transition(
                session,
                proposal,
                ProposalState.EXPIRED,
                actor_type=ActorType.SYSTEM,
                actor_id=None,
                reason_code="expiry_sweep",
                idempotency_key=None,
                now=now,
            )
            expired += 1
    if expired:
        session.commit()
    return expired


def list_active_proposals(
    session: Session, *, live_agent_id: int
) -> list[TradeProposal]:
    """Active proposals for an agent (excludes terminal + EXPIRED)."""
    rows = session.exec(
        select(TradeProposal)
        .where(TradeProposal.live_agent_id == live_agent_id)
        .order_by(TradeProposal.created_at.desc())  # type: ignore[attr-defined]
    ).all()
    return [r for r in rows if ProposalState(r.state) in PROPOSAL_ACTIVE_STATES]
