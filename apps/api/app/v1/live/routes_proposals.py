"""Trade-proposal routes for ``/v1/live`` (Plan 7, Phase 3A).

Authenticated, owner-scoped, non-submitting proposal lifecycle over HTTP. Every
agent-scoped route authorizes through :func:`live_agent_context`; every mutation
requires an ``Idempotency-Key`` and runs through :func:`run_idempotent`. There is
NO route that sets a lifecycle state directly and NO route that submits or signs
— an approved proposal's terminal output is its stored, sanitized prepared-order
preview. Proposal ids / client-order-ids are server-derived; the frontend can
never invent them. Responses are typed projections; no secret, raw idempotency
key, or internal hash is ever returned.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session, func, select

from app.api.routes_live_execution import provide_market_meta_resolver
from app.trading.execution import proposal_service as PS
from app.trading.models.proposals import ProposalTransition, TradeProposal
from app.v1.live import proposal_schemas as PSch
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent
from app.v1.money import qs
from app.venues.lighter.types import MarketMeta

router = APIRouter(prefix="/v1/live", tags=["live-proposals"])

_MAX_LIMIT = 100
_DEFAULT_TTL_SECONDS = 300


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, _MAX_LIMIT)), max(0, offset)


def _dec_str(value: Optional[Decimal]) -> Optional[str]:
    return None if value is None else qs(value)


def _to_out(p: TradeProposal, *, now: datetime) -> PSch.ProposalOut:
    return PSch.ProposalOut(
        proposal_id=p.proposal_id,
        agent_id=p.agent_id,
        environment=p.environment,
        market=p.market,
        market_id=p.market_id,
        side=p.side,
        order_type=p.order_type,
        time_in_force=p.time_in_force,
        reduce_only=bool(p.reduce_only),
        quantity=qs(p.quantity),
        price=_dec_str(p.price),
        stop_price=_dec_str(p.stop_price),
        take_profit_price=_dec_str(p.take_profit_price),
        rationale=p.rationale,
        confidence=_dec_str(p.confidence),
        state=p.state,
        approval_mode=p.approval_mode,
        client_order_id=p.client_order_id,
        strategy_run_id=p.strategy_run_id,
        market_snapshot_id=p.market_snapshot_id,
        risk_decision_id=p.risk_decision_id,
        generated_at=p.generated_at,
        expires_at=p.expires_at,
        approved_at=p.approved_at,
        rejected_at=p.rejected_at,
        cancelled_at=p.cancelled_at,
        expired_at=p.expired_at,
        is_expired=_aware(p.expires_at) <= now,
        submission_disabled=True,
    )


def _load(ctx: LiveAgentContext, proposal_id: str) -> TradeProposal:
    p = ctx.session.exec(
        select(TradeProposal).where(
            TradeProposal.proposal_id == proposal_id,
            TradeProposal.live_agent_id == ctx.live_agent.id,
        )
    ).first()
    if p is None:
        raise to_http_exception(LiveApiError(LiveErrorCode.PROPOSAL_NOT_FOUND))
    return p


def _parse_decimal(name: str, raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError, TypeError):
        raise to_http_exception(
            LiveApiError(LiveErrorCode.VALIDATION_ERROR, f"{name} is not a valid decimal")
        )
    if not value.is_finite():
        raise to_http_exception(
            LiveApiError(LiveErrorCode.VALIDATION_ERROR, f"{name} must be finite")
        )
    return value


# --------------------------------------------------------------------------- #
# List / get
# --------------------------------------------------------------------------- #
@router.get("/agents/{agent_id}/proposals", response_model=PSch.ProposalListOut)
def list_proposals(
    state: Optional[str] = Query(default=None),
    include_expired: bool = Query(default=False),
    limit: int = Query(default=20),
    offset: int = Query(default=0),
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> PSch.ProposalListOut:
    limit, offset = _bounds(limit, offset)
    now = _now()
    stmt = select(TradeProposal).where(TradeProposal.live_agent_id == ctx.live_agent.id)
    if state:
        stmt = stmt.where(TradeProposal.state == state)
    elif not include_expired:
        # Expired proposals are excluded from the default (active) queue.
        stmt = stmt.where(TradeProposal.state != "EXPIRED")
    total = int(session_count(ctx.session, stmt))
    rows = ctx.session.exec(
        stmt.order_by(TradeProposal.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    ).all()
    return PSch.ProposalListOut(
        items=[_to_out(p, now=now) for p in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def session_count(session: Session, stmt) -> int:
    return int(session.exec(select(func.count()).select_from(stmt.subquery())).one())


@router.get(
    "/agents/{agent_id}/proposals/{proposal_id}", response_model=PSch.ProposalOut
)
def get_proposal(
    proposal_id: str,
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> PSch.ProposalOut:
    return _to_out(_load(ctx, proposal_id), now=_now())


@router.get(
    "/agents/{agent_id}/proposals/{proposal_id}/preview",
    response_model=PSch.PreparedPreviewOut,
)
def get_preview(
    proposal_id: str,
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> PSch.PreparedPreviewOut:
    p = _load(ctx, proposal_id)
    preview = dict(p.prepared_preview_json or {})
    if not preview:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.PROPOSAL_NOT_FOUND, "no prepared preview")
        )
    preview["submission_disabled"] = True
    return PSch.PreparedPreviewOut(**preview)


@router.get(
    "/agents/{agent_id}/proposals/{proposal_id}/history",
    response_model=PSch.ProposalHistoryOut,
)
def get_history(
    proposal_id: str,
    limit: int = Query(default=50),
    offset: int = Query(default=0),
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> PSch.ProposalHistoryOut:
    limit, offset = _bounds(limit, offset)
    p = _load(ctx, proposal_id)
    stmt = select(ProposalTransition).where(ProposalTransition.proposal_pk == p.id)
    total = int(session_count(ctx.session, stmt))
    rows = ctx.session.exec(
        stmt.order_by(ProposalTransition.id.asc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    ).all()
    return PSch.ProposalHistoryOut(
        items=[
            PSch.ProposalTransitionOut(
                prev_state=t.prev_state,
                new_state=t.new_state,
                actor_type=t.actor_type,
                reason_code=t.reason_code,
                idempotency_key_fingerprint=t.idempotency_key_fingerprint,
                correlation_id=t.correlation_id,
                via_reconciliation=bool(t.via_reconciliation),
                created_at=t.created_at,
            )
            for t in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


# --------------------------------------------------------------------------- #
# Create (from an already-computed strategy result)
# --------------------------------------------------------------------------- #
@router.post(
    "/agents/{agent_id}/proposals",
    response_model=PSch.ProposalCreateResultOut,
    status_code=201,
)
def create_proposal_route(
    body: PSch.ProposalCreateIn,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
    market_meta_resolver: Callable[[int, str], MarketMeta] = Depends(
        provide_market_meta_resolver
    ),
):
    now = _now()
    quantity = _parse_decimal("quantity", body.quantity)
    price = _parse_decimal("price", body.price)
    stop_price = _parse_decimal("stop_price", body.stop_price)
    take_profit_price = _parse_decimal("take_profit_price", body.take_profit_price)
    confidence = _parse_decimal("confidence", body.confidence)
    if quantity is None or quantity <= 0:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.VALIDATION_ERROR, "quantity must be > 0")
        )

    if body.expires_at is not None:
        expires_at = _aware(body.expires_at)
    elif body.ttl_seconds is not None:
        if body.ttl_seconds <= 0:
            raise to_http_exception(
                LiveApiError(LiveErrorCode.VALIDATION_ERROR, "ttl_seconds must be > 0")
            )
        expires_at = now + timedelta(seconds=body.ttl_seconds)
    else:
        expires_at = now + timedelta(seconds=_DEFAULT_TTL_SECONDS)

    try:
        meta = market_meta_resolver(body.market_id, body.market)
    except LiveApiError as e:
        raise to_http_exception(e)

    draft = PS.ProposalDraft(
        live_agent_id=ctx.live_agent.id,
        agent_id=ctx.live_agent.agent_id,
        strategy_version_id=body.strategy_version_id,
        environment=ctx.live_agent.environment,
        market=meta.symbol,
        market_id=body.market_id,
        side=body.side,
        order_type=body.order_type,
        time_in_force=body.time_in_force,
        reduce_only=bool(body.reduce_only),
        quantity=quantity,
        price=price,
        stop_price=stop_price,
        take_profit_price=take_profit_price,
        rationale=body.rationale,
        confidence=confidence,
        generated_at=now,
        expires_at=expires_at,
        strategy_run_id=body.strategy_run_id,
        market_snapshot_id=body.market_snapshot_id,
        risk_decision_id=body.risk_decision_id,
        approval_mode=body.approval_mode,
        correlation_id=body.correlation_id,
    )

    try:
        def execute() -> CommandResult:
            try:
                result = PS.create_proposal(
                    ctx.session,
                    draft=draft,
                    meta=meta,
                    idempotency_key=key,
                    actor_type=PS.ActorType.USER,
                    actor_id=ctx.principal.address,
                    now=now,
                )
            except ValueError as ve:
                # OrderIntentInvalid / precision rejections are validation errors.
                raise LiveApiError(LiveErrorCode.VALIDATION_ERROR, str(ve))
            out = PSch.ProposalCreateResultOut(
                proposal=_to_out(result.proposal, now=now),
                created=result.created,
                duplicate_reason=(
                    result.duplicate_reason.value if result.duplicate_reason else None
                ),
            )
            status = 201 if result.created else 200
            return CommandResult(
                status=status,
                body=out.model_dump(mode="json"),
                domain_key=result.proposal.proposal_id,
                operation_reference=f"proposal:{result.proposal.proposal_id}",
            )

        status, data = run_idempotent(
            ctx.session,
            user_id=ctx.user_id,
            operation="create_proposal",
            key=key,
            payload=body.model_dump(mode="json"),
            execute=execute,
            agent_id=ctx.live_agent.id,
            environment=ctx.live_agent.environment,
        )
    except LiveApiError as e:
        raise to_http_exception(e)
    from fastapi import Response

    return Response(
        content=PSch.ProposalCreateResultOut(**data).model_dump_json(),
        status_code=status,
        media_type="application/json",
    )


# --------------------------------------------------------------------------- #
# Approve / reject / cancel (explicit commands; no direct state-set)
# --------------------------------------------------------------------------- #
def _command(
    ctx: LiveAgentContext,
    proposal_id: str,
    key: str,
    operation: str,
    payload: dict,
    apply,
) -> PSch.ProposalOut:
    now = _now()
    try:
        def execute() -> CommandResult:
            proposal = _load_in_service(ctx, proposal_id)
            updated = apply(proposal, now)
            return CommandResult(
                status=200,
                body=_to_out(updated, now=now).model_dump(mode="json"),
                domain_key=updated.proposal_id,
                operation_reference=f"proposal:{updated.proposal_id}:{operation}",
            )

        _, data = run_idempotent(
            ctx.session,
            user_id=ctx.user_id,
            operation=operation,
            key=key,
            payload=payload,
            execute=execute,
            agent_id=ctx.live_agent.id,
            environment=ctx.live_agent.environment,
        )
    except LiveApiError as e:
        raise to_http_exception(e)
    return PSch.ProposalOut(**data)


def _load_in_service(ctx: LiveAgentContext, proposal_id: str) -> TradeProposal:
    p = ctx.session.exec(
        select(TradeProposal).where(
            TradeProposal.proposal_id == proposal_id,
            TradeProposal.live_agent_id == ctx.live_agent.id,
        )
    ).first()
    if p is None:
        raise LiveApiError(LiveErrorCode.PROPOSAL_NOT_FOUND)
    return p


@router.post(
    "/agents/{agent_id}/proposals/{proposal_id}/approve",
    response_model=PSch.ProposalOut,
)
def approve_proposal_route(
    proposal_id: str,
    body: PSch.ProposalApproveIn | None = None,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
) -> PSch.ProposalOut:
    from app.config import settings
    from app.trading.risk.service import evaluate_agent_risk, persist_risk_decision

    def apply(proposal: TradeProposal, now: datetime) -> TradeProposal:
        # Phase 3C: run the authoritative risk engine, persist the decision, and
        # require ALLOW before approval (no bypass). The decision is recorded
        # even when it blocks approval.
        result = evaluate_agent_risk(
            ctx.session, ctx.live_agent, settings=settings, proposal=proposal, now=now
        )
        decision_row = persist_risk_decision(
            ctx.session, result,
            environment=ctx.live_agent.environment,
            live_agent_id=int(ctx.live_agent.id),
            agent_id=int(ctx.live_agent.agent_id),
            proposal_id=proposal.proposal_id,
            market_snapshot_id=proposal.market_snapshot_id,
            now=now,
        )
        if result.decision.value != "ALLOW":
            # Surface the machine-readable reason codes so a block is diagnosable.
            codes = ",".join(c.value for c in result.reason_codes)
            code = (
                LiveErrorCode.RISK_HALTED
                if result.decision.value == "HALT"
                else LiveErrorCode.RISK_BLOCKED
            )
            raise LiveApiError(code, f"risk {result.decision.value}: {codes}")
        return PS.approve_proposal(
            ctx.session,
            proposal=proposal,
            actor_type=PS.ActorType.USER,
            actor_id=ctx.principal.address,
            idempotency_key=key,
            now=now,
            risk_decision=result.decision.value,
            risk_decision_id=decision_row.risk_decision_id,
        )

    return _command(
        ctx, proposal_id, key, "approve_proposal", {"proposal_id": proposal_id}, apply
    )


@router.post(
    "/agents/{agent_id}/proposals/{proposal_id}/reject",
    response_model=PSch.ProposalOut,
)
def reject_proposal_route(
    proposal_id: str,
    body: PSch.ProposalRejectIn | None = None,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
) -> PSch.ProposalOut:
    def apply(proposal: TradeProposal, now: datetime) -> TradeProposal:
        return PS.reject_proposal(
            ctx.session,
            proposal=proposal,
            actor_type=PS.ActorType.USER,
            actor_id=ctx.principal.address,
            idempotency_key=key,
            now=now,
        )

    return _command(
        ctx, proposal_id, key, "reject_proposal", {"proposal_id": proposal_id}, apply
    )


@router.post(
    "/agents/{agent_id}/proposals/{proposal_id}/cancel",
    response_model=PSch.ProposalOut,
)
def cancel_proposal_route(
    proposal_id: str,
    body: PSch.ProposalCancelIn | None = None,
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
) -> PSch.ProposalOut:
    def apply(proposal: TradeProposal, now: datetime) -> TradeProposal:
        return PS.cancel_proposal(
            ctx.session,
            proposal=proposal,
            actor_type=PS.ActorType.USER,
            actor_id=ctx.principal.address,
            idempotency_key=key,
            now=now,
        )

    return _command(
        ctx, proposal_id, key, "cancel_proposal", {"proposal_id": proposal_id}, apply
    )
