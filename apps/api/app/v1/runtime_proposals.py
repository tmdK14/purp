"""Runtime → proposal bridge service (Plan 7).

A thin, authenticated entrypoint that lets an external agent *runtime* drive the
SAME authoritative, non-submitting proposal lifecycle the owner UI uses. It
reuses — never duplicates — the domain services:

* :func:`app.trading.execution.proposal_service.create_proposal` builds the
  server-derived ``proposal_id`` / ``client_order_id`` and the sanitized,
  ``submission_disabled=True`` prepared preview, and is exactly-once on its own
  DB unique constraints.
* :func:`app.trading.risk.service.evaluate_agent_risk` / ``persist_risk_decision``
  are the authoritative risk engine; the runtime reads the verdict but never
  overrides it.

Authorization is the runtime credential itself: a :class:`RuntimePrincipal` is
bound to exactly one ``StrategyAgent`` (``principal.agent_id``), which maps
one-to-one to a ``LiveAgent`` row. Every read/write here is scoped to that
resolved ``LiveAgent`` — a runtime can never reach another agent, a wallet
session, funding, withdrawals, admin, or venue submission. There is NO code path
from these functions into order signing/submission: ``create_proposal`` leaves
the proposal in ``PROPOSED`` and this module never calls ``approve_proposal`` /
``advance_to_submitting``.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional

from sqlmodel import Session, select

from app.config import settings
from app.trading.execution import proposal_service as PS
from app.trading.models.live_agent import LiveAgent
from app.trading.models.proposals import TradeProposal
from app.trading.models.risk import RiskDecision
from app.trading.risk.service import evaluate_agent_risk, persist_risk_decision
from app.v1.live import proposal_schemas as PSch
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.venues.lighter.types import MarketMeta

from .errors import ErrorCode, V1Error
from .models import V1AgentDecision
from .runtime_auth import RuntimePrincipal
from .runtime_market_data import load_allowed_markets
from .runtime_proposal_schemas import (
    RuntimeProposalCreateRequest,
    RuntimeProposalCreateResultOut,
    RuntimeProposalRiskOut,
)

_DEFAULT_TTL_SECONDS = 300
_MAX_LIMIT = 100

# LiveApiError (domain) -> V1Error (runtime wire) mapping. Fail-closed default so
# an unmapped domain error can never leak internals or masquerade as success.
_LIVE_TO_V1: dict[LiveErrorCode, tuple[int, ErrorCode]] = {
    LiveErrorCode.VALIDATION_ERROR: (422, ErrorCode.VALIDATION_ERROR),
    LiveErrorCode.IDEMPOTENCY_CONFLICT: (409, ErrorCode.IDEMPOTENCY_CONFLICT),
    LiveErrorCode.DUPLICATE_PROPOSAL: (409, ErrorCode.IDEMPOTENCY_CONFLICT),
    LiveErrorCode.PROPOSAL_NOT_FOUND: (404, ErrorCode.PROPOSAL_NOT_FOUND),
    LiveErrorCode.PROPOSAL_EXPIRED: (409, ErrorCode.VALIDATION_ERROR),
    LiveErrorCode.EXTERNAL_GATE_BLOCKED: (409, ErrorCode.MARKET_UNAVAILABLE),
    LiveErrorCode.RISK_BLOCKED: (409, ErrorCode.RISK_REJECTED),
    LiveErrorCode.RISK_HALTED: (409, ErrorCode.RISK_REJECTED),
    LiveErrorCode.SUBMISSION_DISABLED: (409, ErrorCode.EXECUTION_DISABLED),
    LiveErrorCode.INVALID_STATE_TRANSITION: (409, ErrorCode.VALIDATION_ERROR),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _map_live_error(err: LiveApiError) -> V1Error:
    status, code = _LIVE_TO_V1.get(err.code, (409, ErrorCode.VALIDATION_ERROR))
    return V1Error(status, code, err.message)


def _parse_decimal(name: str, raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except (InvalidOperation, ValueError, TypeError):
        raise V1Error(422, ErrorCode.VALIDATION_ERROR, f"{name} is not a valid decimal")
    if not value.is_finite():
        raise V1Error(422, ErrorCode.VALIDATION_ERROR, f"{name} must be finite")
    return value


def resolve_live_agent(session: Session, principal: RuntimePrincipal) -> LiveAgent:
    """Resolve the one ``LiveAgent`` operational row bound to this runtime.

    ``LiveAgent.agent_id`` is a UNIQUE FK to ``strategy_agents.id`` and
    ``principal.agent_id`` is that same strategy-agent id, so this is a
    one-to-one lookup. A runtime whose agent has not yet been provisioned for the
    live proposal lifecycle is refused (never auto-provisioned — provisioning
    touches venue sub-accounts and is out of the runtime's authority).
    """
    live_agent = session.exec(
        select(LiveAgent).where(LiveAgent.agent_id == principal.agent_id)
    ).first()
    if live_agent is None or live_agent.id is None:
        raise V1Error(
            409,
            ErrorCode.DEPLOYMENT_UNAVAILABLE,
            "Agent is not provisioned for the live proposal lifecycle",
        )
    return live_agent


def _latest_risk_decision(
    session: Session, live_agent: LiveAgent, proposal_id: str
) -> Optional[RiskDecision]:
    return session.exec(
        select(RiskDecision)
        .where(
            RiskDecision.proposal_id == proposal_id,
            RiskDecision.live_agent_id == live_agent.id,
        )
        .order_by(RiskDecision.id.desc())  # type: ignore[attr-defined]
    ).first()


def _risk_out(
    proposal_id: str, row: Optional[RiskDecision]
) -> RuntimeProposalRiskOut:
    if row is None:
        return RuntimeProposalRiskOut(proposal_id=proposal_id)
    return RuntimeProposalRiskOut(
        proposal_id=proposal_id,
        decision=row.decision,
        scope=row.scope,
        reason_codes=list(row.reason_codes or []),
        summary=row.summary,
        risk_decision_id=row.risk_decision_id,
        evaluated_at=row.created_at,
    )


def _validate_decision_link(
    session: Session, principal: RuntimePrincipal, decision_id: Optional[int]
) -> Optional[int]:
    if decision_id is None:
        return None
    row = session.exec(
        select(V1AgentDecision).where(
            V1AgentDecision.id == decision_id,
            V1AgentDecision.agent_id == principal.agent_id,
        )
    ).first()
    if row is None:
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "decision_id does not reference a decision owned by this agent",
        )
    return row.id


def create_runtime_proposal(
    session: Session,
    principal: RuntimePrincipal,
    request: RuntimeProposalCreateRequest,
    idempotency_key: str,
    market_meta_resolver: Callable[[int, str], MarketMeta],
    *,
    commit: bool = True,
) -> RuntimeProposalCreateResultOut:
    """Create (or idempotently return) a proposal, then evaluate authoritative
    risk, all within the runtime credential's own agent scope."""
    now = _now()
    live_agent = resolve_live_agent(session, principal)

    # Market eligibility is governed by the vault allow-list -- the SAME
    # fail-closed source of truth the runtime market-data/context paths enforce
    # (empty allow-list => deny-all; a missing VaultRiskLimits row =>
    # DEPLOYMENT_UNAVAILABLE). Calling the identical loader guarantees the
    # non-submitting proposal path is never more permissive than the market-data
    # path reading the same configuration, and that a missing/empty explicit
    # permission can never broaden authority. This gate runs before metadata
    # resolution and before authoritative risk, so a disallowed market fails
    # closed without any external read or risk evaluation. The mandate's
    # permitted_markets (if any) remains an additional, narrowing restriction
    # applied later inside the risk engine.
    allowed_markets = load_allowed_markets(session, principal)
    requested_market = (request.market or "").strip().upper()
    if requested_market not in allowed_markets:
        raise V1Error(
            422,
            ErrorCode.UNSUPPORTED_MARKET,
            "Market is not allowed for this runtime",
            {"market": request.market},
        )

    quantity = _parse_decimal("quantity", request.quantity)
    if quantity is None or quantity <= 0:
        raise V1Error(422, ErrorCode.VALIDATION_ERROR, "quantity must be > 0")
    price = _parse_decimal("price", request.price)
    stop_price = _parse_decimal("stop_price", request.stop_price)
    take_profit_price = _parse_decimal("take_profit_price", request.take_profit_price)
    confidence = _parse_decimal("confidence", request.confidence)

    if request.expires_at is not None and request.ttl_seconds is not None:
        raise V1Error(
            422,
            ErrorCode.VALIDATION_ERROR,
            "provide at most one of expires_at / ttl_seconds",
        )
    if request.expires_at is not None:
        expires_at = request.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    elif request.ttl_seconds is not None:
        if request.ttl_seconds <= 0:
            raise V1Error(422, ErrorCode.VALIDATION_ERROR, "ttl_seconds must be > 0")
        expires_at = now + timedelta(seconds=request.ttl_seconds)
    else:
        expires_at = now + timedelta(seconds=_DEFAULT_TTL_SECONDS)

    decision_id = _validate_decision_link(session, principal, request.decision_id)

    try:
        meta = market_meta_resolver(request.market_id, request.market)
    except LiveApiError as err:
        raise _map_live_error(err)

    draft = PS.ProposalDraft(
        live_agent_id=int(live_agent.id),
        agent_id=int(live_agent.agent_id),
        strategy_version_id=principal.agent_version_id,
        environment=live_agent.environment,
        market=meta.symbol,
        market_id=request.market_id,
        side=request.side,
        order_type=request.order_type,
        time_in_force=request.time_in_force,
        reduce_only=bool(request.reduce_only),
        quantity=quantity,
        price=price,
        stop_price=stop_price,
        take_profit_price=take_profit_price,
        rationale=request.rationale,
        confidence=confidence,
        generated_at=now,
        expires_at=expires_at,
        strategy_run_id=None,
        market_snapshot_id=None,
        risk_decision_id=None,
        approval_mode="MANUAL",
        correlation_id=f"decision:{decision_id}" if decision_id is not None else "",
    )

    try:
        result = PS.create_proposal(
            session,
            draft=draft,
            meta=meta,
            idempotency_key=idempotency_key,
            actor_type=PS.ActorType.AUTONOMOUS_RUNTIME,
            actor_id=f"deployment:{principal.deployment_id}",
            now=now,
        )
    except ValueError as ve:
        # OrderIntentInvalid / precision rejections are validation errors.
        raise V1Error(422, ErrorCode.VALIDATION_ERROR, str(ve))
    except LiveApiError as err:
        raise _map_live_error(err)

    proposal = result.proposal

    # Authoritative risk: evaluate + persist exactly once per proposal. On an
    # idempotent replay (created is False) reuse the existing decision rather
    # than writing a duplicate.
    risk_row = _latest_risk_decision(session, live_agent, proposal.proposal_id)
    if risk_row is None:
        risk_result = evaluate_agent_risk(
            session,
            live_agent,
            settings=settings,
            proposal=proposal,
            now=now,
            include_expiry=False,
        )
        risk_row = persist_risk_decision(
            session,
            risk_result,
            environment=live_agent.environment,
            live_agent_id=int(live_agent.id),
            agent_id=int(live_agent.agent_id),
            proposal_id=proposal.proposal_id,
            market_snapshot_id=proposal.market_snapshot_id,
            now=now,
        )

    if commit:
        session.commit()
        session.refresh(proposal)

    return RuntimeProposalCreateResultOut(
        proposal=PSch_to_out(proposal, now=now),
        created=result.created,
        duplicate_reason=(
            result.duplicate_reason.value if result.duplicate_reason else None
        ),
        risk=_risk_out(proposal.proposal_id, risk_row),
    )


def list_runtime_proposals(
    session: Session,
    principal: RuntimePrincipal,
    *,
    state: Optional[str] = None,
    include_expired: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> "PSch.ProposalListOut":
    live_agent = resolve_live_agent(session, principal)
    limit = max(1, min(limit, _MAX_LIMIT))
    offset = max(0, offset)
    now = _now()
    stmt = select(TradeProposal).where(TradeProposal.live_agent_id == live_agent.id)
    if state:
        stmt = stmt.where(TradeProposal.state == state)
    elif not include_expired:
        stmt = stmt.where(TradeProposal.state != "EXPIRED")
    rows = session.exec(
        stmt.order_by(TradeProposal.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    ).all()
    total_rows = session.exec(
        select(TradeProposal.id).where(TradeProposal.live_agent_id == live_agent.id)
    ).all()
    return PSch.ProposalListOut(
        items=[PSch_to_out(p, now=now) for p in rows],
        total=len(total_rows),
        limit=limit,
        offset=offset,
    )


def _load_owned(
    session: Session, principal: RuntimePrincipal, proposal_id: str
) -> tuple[LiveAgent, TradeProposal]:
    live_agent = resolve_live_agent(session, principal)
    proposal = session.exec(
        select(TradeProposal).where(
            TradeProposal.proposal_id == proposal_id,
            TradeProposal.live_agent_id == live_agent.id,
        )
    ).first()
    if proposal is None:
        raise V1Error(404, ErrorCode.PROPOSAL_NOT_FOUND, "proposal not found")
    return live_agent, proposal


def get_runtime_proposal(
    session: Session, principal: RuntimePrincipal, proposal_id: str
) -> "PSch.ProposalOut":
    _, proposal = _load_owned(session, principal, proposal_id)
    return PSch_to_out(proposal, now=_now())


def get_runtime_proposal_risk(
    session: Session, principal: RuntimePrincipal, proposal_id: str
) -> RuntimeProposalRiskOut:
    live_agent, proposal = _load_owned(session, principal, proposal_id)
    row = _latest_risk_decision(session, live_agent, proposal.proposal_id)
    return _risk_out(proposal.proposal_id, row)


def get_runtime_proposal_preview(
    session: Session, principal: RuntimePrincipal, proposal_id: str
) -> "PSch.PreparedPreviewOut":
    _, proposal = _load_owned(session, principal, proposal_id)
    preview = dict(proposal.prepared_preview_json or {})
    if not preview:
        raise V1Error(404, ErrorCode.PROPOSAL_NOT_FOUND, "no prepared preview")
    # Invariant: the runtime bridge is non-submitting, always.
    preview["submission_disabled"] = True
    return PSch.PreparedPreviewOut(**preview)


def PSch_to_out(proposal: TradeProposal, *, now: datetime) -> "PSch.ProposalOut":
    """Project a ``TradeProposal`` to the shared wire schema.

    Reuses the single authoritative projection defined for the owner surface so
    there is exactly one ``ProposalOut`` shape across the product.
    """
    from app.v1.live.routes_proposals import _to_out

    return _to_out(proposal, now=now)
