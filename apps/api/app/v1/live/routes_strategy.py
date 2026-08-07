"""Strategy evaluation routes for ``/v1/live`` (Plan 7, Phase 3B).

Owner-scoped, NON-SUBMITTING strategy evaluation. ``POST .../strategy/evaluate``
runs the deterministic evaluator over the latest market bars, records a
:class:`StrategyRun` + per-market :class:`StrategySignal`s, and creates
non-submitting Phase 3A proposals for ``should_enter`` signals. Read routes list
runs and return a run's signals. The market-data builder is injected as a
dependency (default is snapshot-backed via ``route_testing`` and fails closed on
venue metadata); tests override it. Nothing here signs or submits.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, func, select

from app.trading.execution.proposal_service import ActorType
from app.trading.models.strategy_runs import StrategyRun, StrategySignal
from app.trading.strategy.evaluation import MarketData, evaluate_agent
from app.trading.strategy.spec_loader import load_active_spec
from app.v1.live.dependencies import (
    LiveAgentContext,
    idempotency_key_header,
    live_agent_context,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.v1.live.idempotency import CommandResult, run_idempotent
from app.v1.money import qs

router = APIRouter(prefix="/v1/live", tags=["live-strategy"])

_MAX_LIMIT = 100

# The builder resolves the strategy universe into evaluable market bars +
# venue metadata. Injected so tests can provide synthetic bars without seeding
# snapshots, and so production can wire the real snapshot + venue-meta sources.
MarketDataBuilder = Callable[[Session, object], list[MarketData]]


def provide_market_data_builder() -> MarketDataBuilder:
    """Default builder: snapshot-backed bars; fails closed on venue metadata.

    In this non-submitting phase no venue metadata source is wired, so the
    default raises ``EXTERNAL_GATE_BLOCKED`` when a market resolves — a
    deployment injects a real resolver, and tests inject synthetic data.
    """

    def _build(session: Session, spec: object) -> list[MarketData]:
        from app.services.route_testing import _build_bars, _resolve_markets

        markets = _resolve_markets(session, spec)  # type: ignore[arg-type]
        if not markets:
            return []
        raise LiveApiError(
            LiveErrorCode.EXTERNAL_GATE_BLOCKED,
            "venue market metadata source is not configured",
        )

    return _build


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _bounds(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, _MAX_LIMIT)), max(0, offset)


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StrategySignalOut(_Out):
    market: str
    market_id: int
    should_enter: bool
    side: str
    order_type: str
    time_in_force: str
    confidence: Optional[str]
    quantity: Optional[str]
    price: Optional[str]
    stop_price: Optional[str]
    take_profit_price: Optional[str]
    rationale: str
    market_snapshot_id: Optional[str]
    proposal_id: Optional[str]
    created_at: datetime


class StrategyRunOut(_Out):
    run_id: str
    agent_id: int
    environment: str
    spec_hash: str
    compiler_version: str
    status: str
    evaluated_at: datetime
    bar_timestamp: Optional[datetime]
    markets_evaluated: int
    signals_emitted: int
    proposals_created: int
    created_at: datetime


class StrategyRunListOut(_Out):
    items: list[StrategyRunOut]
    total: int
    limit: int
    offset: int


class StrategyRunDetailOut(_Out):
    run: StrategyRunOut
    signals: list[StrategySignalOut]


def _run_out(r: StrategyRun) -> StrategyRunOut:
    return StrategyRunOut(
        run_id=r.run_id, agent_id=r.agent_id, environment=r.environment,
        spec_hash=r.spec_hash, compiler_version=r.compiler_version, status=r.status,
        evaluated_at=r.evaluated_at, bar_timestamp=r.bar_timestamp,
        markets_evaluated=r.markets_evaluated, signals_emitted=r.signals_emitted,
        proposals_created=r.proposals_created, created_at=r.created_at,
    )


def _dec(v) -> Optional[str]:
    return None if v is None else qs(v)


def _signal_out(s: StrategySignal) -> StrategySignalOut:
    return StrategySignalOut(
        market=s.market, market_id=s.market_id, should_enter=bool(s.should_enter),
        side=s.side, order_type=s.order_type, time_in_force=s.time_in_force,
        confidence=_dec(s.confidence), quantity=_dec(s.quantity), price=_dec(s.price),
        stop_price=_dec(s.stop_price), take_profit_price=_dec(s.take_profit_price),
        rationale=s.rationale, market_snapshot_id=s.market_snapshot_id,
        proposal_id=s.proposal_id, created_at=s.created_at,
    )


@router.post(
    "/agents/{agent_id}/strategy/evaluate", response_model=StrategyRunDetailOut
)
def evaluate_strategy(
    ctx: LiveAgentContext = Depends(live_agent_context),
    key: str = Depends(idempotency_key_header),
    build_market_data: MarketDataBuilder = Depends(provide_market_data_builder),
) -> StrategyRunDetailOut:
    now = _now()
    try:
        loaded = load_active_spec(ctx.session, ctx.live_agent)

        def execute() -> CommandResult:
            market_data = build_market_data(ctx.session, loaded.spec)
            outcome = evaluate_agent(
                ctx.session,
                live_agent=ctx.live_agent,
                loaded_spec=loaded,
                market_data=market_data,
                now=now,
                create_proposals=True,
            )
            body = StrategyRunDetailOut(
                run=_run_out(outcome.run),
                signals=[_signal_out(s) for s in outcome.signals],
            ).model_dump(mode="json")
            return CommandResult(
                status=200, body=body, domain_key=outcome.run.run_id,
                operation_reference=f"strategy_run:{outcome.run.run_id}",
            )

        _, data = run_idempotent(
            ctx.session, user_id=ctx.user_id, operation="evaluate_strategy",
            key=key, payload={"agent_id": ctx.live_agent.id}, execute=execute,
            agent_id=ctx.live_agent.id, environment=ctx.live_agent.environment,
        )
    except LiveApiError as e:
        raise to_http_exception(e)
    return StrategyRunDetailOut(**data)


@router.get("/agents/{agent_id}/strategy/runs", response_model=StrategyRunListOut)
def list_runs(
    limit: int = Query(default=20),
    offset: int = Query(default=0),
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> StrategyRunListOut:
    limit, offset = _bounds(limit, offset)
    stmt = select(StrategyRun).where(StrategyRun.live_agent_id == ctx.live_agent.id)
    total = int(ctx.session.exec(select(func.count()).select_from(stmt.subquery())).one())
    rows = ctx.session.exec(
        stmt.order_by(StrategyRun.created_at.desc()).offset(offset).limit(limit)  # type: ignore[attr-defined]
    ).all()
    return StrategyRunListOut(
        items=[_run_out(r) for r in rows], total=total, limit=limit, offset=offset
    )


@router.get(
    "/agents/{agent_id}/strategy/runs/{run_id}", response_model=StrategyRunDetailOut
)
def get_run(
    run_id: str,
    ctx: LiveAgentContext = Depends(live_agent_context),
) -> StrategyRunDetailOut:
    run = ctx.session.exec(
        select(StrategyRun).where(
            StrategyRun.run_id == run_id,
            StrategyRun.live_agent_id == ctx.live_agent.id,
        )
    ).first()
    if run is None:
        raise to_http_exception(
            LiveApiError(LiveErrorCode.AGENT_NOT_FOUND, "strategy run not found")
        )
    signals = ctx.session.exec(
        select(StrategySignal).where(StrategySignal.run_pk == run.id).order_by(StrategySignal.id.asc())  # type: ignore[attr-defined]
    ).all()
    return StrategyRunDetailOut(
        run=_run_out(run), signals=[_signal_out(s) for s in signals]
    )
