"""Deterministic, non-submitting strategy evaluation engine (Plan 7, Phase 3B).

Given a live agent's validated strategy spec and the latest market bars, this
engine reuses the existing compiler (:func:`app.services.strategy_compiler.
compile_spec`) to evaluate the most recent bar per market, records a
:class:`StrategyRun` + per-market :class:`StrategySignal` facts, and — for each
``should_enter`` signal — creates a NON-SUBMITTING Phase 3A
:class:`~app.trading.models.proposals.TradeProposal` via
:func:`app.trading.execution.proposal_service.create_proposal`.

It is a pure adapter: bars and market metadata are supplied by the caller (the
route wires the real snapshot-backed sources; tests inject synthetic bars), so
the engine has no network dependency and is fully deterministic. Re-evaluating
the same bar slot is idempotent (stable ``run_id`` + deterministic proposal
identity); it never creates a duplicate run or proposal, and it never submits.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, Sequence

from sqlmodel import Session, select

from app.services.strategy_compiler import Bar, compile_spec
from app.trading.execution.proposal_service import ActorType, create_proposal
from app.trading.models.strategy_runs import (
    StrategyRun,
    StrategyRunStatus,
    StrategySignal,
)
from app.trading.strategy import sizing as sizing_mod
from app.trading.strategy.run_identity import (
    compute_strategy_run_id,
    market_snapshot_id_for,
)
from app.trading.strategy.signal_mapping import map_evaluation_to_draft, signal_confidence
from app.trading.strategy.spec_loader import LoadedSpec
from app.venues.lighter.types import MarketMeta

__all__ = ["MarketData", "EvaluationOutcome", "evaluate_agent"]


@dataclass(frozen=True, slots=True)
class MarketData:
    symbol: str
    market_id: int
    bars: Sequence[Bar]
    meta: MarketMeta


@dataclass(frozen=True, slots=True)
class EvaluationOutcome:
    run: StrategyRun
    signals: list[StrategySignal]
    created_proposal_ids: list[str]
    created: bool


def _latest_bar_timestamp(market_data: Sequence[MarketData]) -> Optional[datetime]:
    stamps = [md.bars[-1].timestamp for md in market_data if md.bars]
    return max(stamps) if stamps else None


def evaluate_agent(
    session: Session,
    *,
    live_agent,
    loaded_spec: LoadedSpec,
    market_data: Sequence[MarketData],
    now: Optional[datetime] = None,
    reference_equity_usd: Decimal = sizing_mod.DEFAULT_REFERENCE_EQUITY_USD,
    create_proposals: bool = True,
    correlation_id: str = "",
) -> EvaluationOutcome:
    """Evaluate one slot and record the run + signals (+ optional proposals)."""
    now = now or datetime.now(timezone.utc)
    spec = loaded_spec.spec
    spec_hash = loaded_spec.spec_hash
    version_id = int(loaded_spec.agent_version.id)  # type: ignore[arg-type]
    environment = live_agent.environment

    bar_ts = _latest_bar_timestamp(market_data)
    run_id = compute_strategy_run_id(
        environment=environment,
        live_agent_id=int(live_agent.id),
        strategy_version_id=version_id,
        spec_hash=spec_hash,
        bar_timestamp=bar_ts,
    )

    # Idempotent: an identical slot returns the existing run + its signals.
    existing = session.exec(
        select(StrategyRun).where(StrategyRun.run_id == run_id)
    ).first()
    if existing is not None:
        sigs = session.exec(
            select(StrategySignal).where(StrategySignal.run_pk == existing.id)
        ).all()
        return EvaluationOutcome(
            run=existing,
            signals=list(sigs),
            created_proposal_ids=[s.proposal_id for s in sigs if s.proposal_id],
            created=False,
        )

    compiled = compile_spec(spec)
    warmup = compiled.warmup_bars

    pending_signals: list[dict] = []
    created_proposal_ids: list[str] = []
    markets_evaluated = 0

    for md in market_data:
        bars = list(md.bars)
        if not bars or len(bars) <= warmup:
            continue  # insufficient history to evaluate this market
        markets_evaluated += 1
        series = compiled.indicator_series(bars)
        idx = len(bars) - 1
        ev = compiled.evaluate(bars, idx, series)
        blocked = {
            "blocked_by": list(ev.blocked_by),
            "detail": [[n, bool(ok)] for n, ok in ev.detail],
            "entry": ev.entry,
            "confirmation": ev.confirmation,
        }
        close = bars[idx].close
        sig: dict = {
            "market": md.symbol,
            "market_id": md.market_id,
            "should_enter": bool(ev.should_enter),
            "confidence": signal_confidence(ev),
            "rationale": (spec.thesis or "")[:2000],
            "blocked_by": blocked,
            "market_snapshot_id": market_snapshot_id_for(
                market_id=md.market_id, bar_timestamp=bars[idx].timestamp
            ),
            "side": "buy",
            "order_type": "",
            "time_in_force": "",
            "quantity": None,
            "price": None,
            "stop_price": None,
            "take_profit_price": None,
            "proposal_id": None,
        }

        if ev.should_enter and close is not None:
            price = Decimal(str(close))
            if price > 0:
                draft = map_evaluation_to_draft(
                    live_agent_id=int(live_agent.id),
                    agent_id=int(live_agent.agent_id),
                    strategy_version_id=version_id,
                    environment=environment,
                    spec=spec,
                    evaluation=ev,
                    market=md.symbol,
                    market_id=md.market_id,
                    price=price,
                    meta=md.meta,
                    strategy_run_id=run_id,
                    bar_timestamp=bars[idx].timestamp,
                    now=now,
                    reference_equity_usd=reference_equity_usd,
                    correlation_id=correlation_id,
                )
                sig.update(
                    side=draft.side,
                    order_type=draft.order_type,
                    time_in_force=draft.time_in_force,
                    quantity=draft.quantity,
                    price=draft.price,
                    stop_price=draft.stop_price,
                    take_profit_price=draft.take_profit_price,
                )
                if create_proposals:
                    try:
                        result = create_proposal(
                            session,
                            draft=draft,
                            meta=md.meta,
                            idempotency_key=f"stratrun:{run_id}:{md.market_id}",
                            actor_type=ActorType.SYSTEM,
                            actor_id=None,
                            now=now,
                        )
                        sig["proposal_id"] = result.proposal.proposal_id
                        if result.created:
                            created_proposal_ids.append(result.proposal.proposal_id)
                    except ValueError:
                        # Order failed venue validation (precision/min-size): record
                        # the signal without a proposal rather than crash the run.
                        sig["blocked_by"]["order_invalid"] = True
        pending_signals.append(sig)

    signals_emitted = sum(1 for s in pending_signals if s["should_enter"])
    status = (
        StrategyRunStatus.NO_DATA.value
        if markets_evaluated == 0
        else StrategyRunStatus.COMPLETED.value
    )

    run = StrategyRun(
        run_id=run_id,
        live_agent_id=int(live_agent.id),
        agent_id=int(live_agent.agent_id),
        strategy_version_id=version_id,
        spec_hash=spec_hash,
        compiler_version=compiled.compiler_version,
        environment=environment,
        status=status,
        evaluated_at=now,
        bar_timestamp=bar_ts,
        markets_evaluated=markets_evaluated,
        signals_emitted=signals_emitted,
        proposals_created=len(created_proposal_ids),
        detail={"warmup_bars": warmup, "markets": len(market_data)},
        correlation_id=correlation_id,
        created_at=now,
    )
    session.add(run)
    session.flush()  # assign run.id for the signal FK

    signal_rows: list[StrategySignal] = []
    for s in pending_signals:
        row = StrategySignal(run_pk=int(run.id), run_id=run_id, created_at=now, **s)
        session.add(row)
        signal_rows.append(row)
    session.commit()
    session.refresh(run)
    for row in signal_rows:
        session.refresh(row)

    return EvaluationOutcome(
        run=run,
        signals=signal_rows,
        created_proposal_ids=created_proposal_ids,
        created=True,
    )
