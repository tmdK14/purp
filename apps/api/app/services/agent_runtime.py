"""One evaluation cycle of a deployed agent.

The cycle is exactly §9's:

    trigger → load approved version → collect data → validate freshness →
    evaluate rules → propose → deterministic risk checks → paper fill →
    reconcile → metrics → evidence and activity

No model is consulted anywhere in here. The strategy was designed by one, but
running it is arithmetic — which is what makes a decision record reproducible
and a backtest comparable to live behaviour.

Records are stamped `paper` from the deployment's actual mode, so paper, shadow
and live results are never mistaken for one another (§2).

Both sides of a position cross the live bridge. Entries call `bridge_decision`
after the internal fill is recorded; exits do the same from `_close_position`,
which every protective path — stop-loss, take-profit, drawdown halt, daily-loss
halt, close-all — funnels through. An exit that reached only Purp's own books
would leave a real position open while the agent reported flat, defeating all of
those at once, so a failed live exit halts the deployment rather than continuing.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

from sqlmodel import Session, select

from ..models import (
    AgentActivityEvent, AgentAlert, AgentDecision, AgentDeployment, AgentMetricSnapshot,
    AgentPositionSnapshot, AgentRouteVersion, AgentRun, DecisionSource, Market, MarketSnapshot,
    StrategyAgent, Venue as VenueModel, utcnow,
)
from ..schemas.strategy_spec import DataSource, StrategySpec
from . import agent_live, agent_network
from .agent_risk import PortfolioState, RiskVerdict, check_entry, check_exit, should_halt
from .strategy_compiler import Bar, CompiledStrategy, compile_spec
from .route_testing import _build_bars, _resolve_markets

RUNTIME_VERSION = "agent-runtime-v1"


class RunSkipped(Exception):
    """This cycle produced no evaluation, for a stated reason."""


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


@dataclass
class MarketView:
    symbol: str
    bars: list[Bar]
    series: dict
    index: int
    price: float
    data_age_seconds: float


# ---- State ------------------------------------------------------------------


def load_portfolio(session: Session, deployment: AgentDeployment) -> PortfolioState:
    """Reconstruct the live portfolio from open position rows."""
    rows = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.status == "open",
        )
    ).all()
    positions: dict[str, float] = {}
    for row in rows:
        signed = row.size_usd if row.side == "long" else -row.size_usd
        positions[row.symbol] = positions.get(row.symbol, 0.0) + signed

    closed = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.status == "closed",
        )
    ).all()
    last_closed: dict[str, datetime] = {}
    for row in closed:
        stamp = _aware(row.timestamp)
        if row.symbol not in last_closed or stamp > last_closed[row.symbol]:
            last_closed[row.symbol] = stamp

    return PortfolioState(
        equity_usd=deployment.equity_usd,
        day_start_equity_usd=deployment.day_start_equity_usd,
        peak_equity_usd=deployment.peak_equity_usd,
        open_positions=positions,
        last_closed_at=last_closed,
    )


def _roll_day_boundary(deployment: AgentDeployment, now: datetime) -> None:
    """Reset the daily loss baseline once per UTC day.

    Without this the "daily" limit would silently become an all-time limit after
    the first losing day, halting an agent that had actually recovered.
    """
    today = now.strftime("%Y-%m-%d")
    if deployment.day_started_on != today:
        deployment.day_started_on = today
        deployment.day_start_equity_usd = deployment.equity_usd


# ---- Evidence ---------------------------------------------------------------


def _record_sources(
    session: Session,
    decision: AgentDecision,
    view: MarketView,
    spec: StrategySpec,
    *,
    decisive: bool,
) -> None:
    """Tie a decision to the observations it rested on.

    One row per data family the spec actually required, carrying the value read
    and how old it was. That is what lets the evidence window answer "what was
    used, where did it come from, how old was it, did it matter".
    """
    bar = view.bars[view.index]
    field_for = {
        DataSource.market_price: ("close", "mark price"),
        DataSource.funding: ("funding_rate", "funding rate"),
        DataSource.open_interest: ("open_interest", "open interest"),
        DataSource.trade_flow: ("volume_delta", "trade flow"),
        DataSource.wallet_positions: ("wallet_net_exposure", "tracked-wallet net exposure"),
        DataSource.wallet_scores: ("wallet_consensus", "wallet consensus"),
    }
    venue = spec.execution.venues[0].value if spec.execution.venues else ""
    for requirement in spec.data_requirements:
        mapped = field_for.get(requirement.source)
        if mapped is None:
            continue
        attribute, label = mapped
        value = bar.get(attribute)
        if value is None:
            continue
        session.add(DecisionSource(
            decision_id=decision.id,
            role="trigger" if requirement.source is DataSource.market_price else "confirmation",
            origin=f"{venue}:{view.symbol}",
            extracted_fact=f"{label} for {view.symbol}",
            observed_value=f"{value:.6g}",
            observed_at=bar.timestamp,
            age_seconds=view.data_age_seconds,
            influence="decisive" if decisive and requirement.required else "context",
        ))


def _activity(
    session: Session,
    deployment: AgentDeployment,
    run: AgentRun,
    kind: str,
    summary: str,
    *,
    severity: str = "info",
    decision_id: Optional[int] = None,
    detail: Optional[dict] = None,
) -> None:
    session.add(AgentActivityEvent(
        agent_id=deployment.agent_id, deployment_id=deployment.id, run_id=run.id,
        decision_id=decision_id, kind=kind, summary=summary, severity=severity,
        detail_json=json.dumps(detail or {}, default=str),
    ))


def _alert(
    session: Session, deployment: AgentDeployment, alert_type: str, message: str,
    severity: str = "warning", detail: Optional[dict] = None,
) -> None:
    session.add(AgentAlert(
        agent_id=deployment.agent_id, deployment_id=deployment.id, alert_type=alert_type,
        severity=severity, message=message, detail_json=json.dumps(detail or {}, default=str),
    ))


# ---- The cycle --------------------------------------------------------------


# Ceiling on bars replayed in one cycle. A deployment resumed after a long pause
# would otherwise try to evaluate every bar since it stopped — tens of thousands
# on a 1m timeframe — inside a single worker slot. Truncating is the right
# trade: the skipped span is reported as a data gap, and the agent catches up
# over subsequent cycles instead of stalling the worker.
MAX_CATCHUP_BARS = 500


def _market_steps(
    session: Session,
    spec: StrategySpec,
    compiled: CompiledStrategy,
    now: datetime,
    since: Optional[datetime],
) -> tuple[list[list[MarketView]], list[str], Optional[datetime]]:
    """Group every unevaluated bar into chronological evaluation steps.

    Returns one list of `MarketView` per distinct bar timestamp, oldest first, so
    the caller can walk forward in time exactly as the simulator does.

    Freshness is deliberately asymmetric. For the newest bar, `data_age_seconds`
    is measured against the wall clock — that is real staleness and must gate
    trading. For a catch-up bar it is measured against the bar that followed it,
    because that bar *was* fresh when it closed; charging it the replay delay
    would reject every catch-up entry and silently reintroduce the gap this
    function exists to close. This mirrors the backtest, where a signal at bar
    `i` fills at `i+1` with no staleness penalty.
    """
    per_market: dict[str, list[MarketView]] = {}
    problems: list[str] = []
    newest_seen: Optional[datetime] = None

    for symbol, market in _resolve_markets(session, spec).items():
        bars, _coverage = _build_bars(session, market, spec, replay=False)
        if len(bars) < compiled.warmup_bars + 1:
            problems.append(f"{symbol}: only {len(bars)} bars, need {compiled.warmup_bars + 1}")
            continue

        last_index = len(bars) - 1
        # Never evaluate before warmup completes: an indicator without its
        # lookback is not a weaker signal, it is a wrong one.
        first_index = compiled.warmup_bars
        if since is not None:
            unevaluated = [
                i for i in range(first_index, len(bars))
                if _aware(bars[i].timestamp) > _aware(since)
            ]
        else:
            # First cycle for this deployment: evaluate the newest bar only,
            # rather than replaying the entire history as if it were live.
            unevaluated = [last_index]

        if len(unevaluated) > MAX_CATCHUP_BARS:
            dropped = len(unevaluated) - MAX_CATCHUP_BARS
            problems.append(
                f"{symbol}: {dropped} bar(s) too far behind to replay in one cycle"
            )
            unevaluated = unevaluated[-MAX_CATCHUP_BARS:]

        series = compiled.indicator_series(bars)
        for i in unevaluated:
            price = bars[i].close
            if price is None:
                if i == last_index:
                    problems.append(f"{symbol}: no price on the latest bar")
                continue
            timestamp = _aware(bars[i].timestamp)
            if i == last_index:
                age = (now - timestamp).total_seconds()
            else:
                age = (_aware(bars[i + 1].timestamp) - timestamp).total_seconds()
            per_market.setdefault(symbol, []).append(MarketView(
                symbol=symbol, bars=bars, series=series, index=i,
                price=price, data_age_seconds=age,
            ))
            if newest_seen is None or timestamp > newest_seen:
                newest_seen = timestamp

    # Regroup by bar timestamp so every market advances together and exits still
    # precede entries within each step.
    by_timestamp: dict[datetime, list[MarketView]] = {}
    for views in per_market.values():
        for view in views:
            by_timestamp.setdefault(_aware(view.bars[view.index].timestamp), []).append(view)

    steps = [by_timestamp[key] for key in sorted(by_timestamp)]
    return steps, problems, newest_seen


def run_once(
    session: Session,
    deployment: AgentDeployment,
    *,
    trigger: str = "scheduled",
    idempotency_key: str = "",
    now: Optional[datetime] = None,
) -> AgentRun:
    """Evaluate one cycle. Always returns a persisted AgentRun."""
    now = now or datetime.now(timezone.utc)
    # The key encodes what must not happen twice. For a scheduled run that is the
    # *slot*: re-evaluating the same slot would double the agent's positions, so
    # it keys on the due time. A manual run is a deliberate extra evaluation and
    # gets a unique key — keying it on the clock made two clicks in the same
    # second collide on the unique index and raise instead of running.
    if not idempotency_key:
        if trigger == "scheduled":
            slot = deployment.next_run_at or now
            idempotency_key = f"{deployment.id}:scheduled:{int(_aware(slot).timestamp())}"
        else:
            idempotency_key = f"{deployment.id}:{trigger}:{uuid4().hex}"
    run = AgentRun(
        deployment_id=deployment.id, agent_id=deployment.agent_id, trigger=trigger,
        idempotency_key=idempotency_key, started_at=now,
    )
    session.add(run)
    session.flush()

    started = utcnow()
    try:
        version = session.get(AgentRouteVersion, deployment.route_version_id)
        if version is None:
            raise RunSkipped("the approved route version is missing")
        # The running agent evaluates the exact bytes that were approved.
        spec = StrategySpec.model_validate(json.loads(version.spec_json))
        compiled = compile_spec(spec)
        if compiled.spec_hash != deployment.spec_hash:
            raise RunSkipped(
                "the approved specification no longer matches its recorded hash; refusing to trade"
            )

        _roll_day_boundary(deployment, now)
        state = load_portfolio(session, deployment)

        halt, halt_reason = should_halt(spec, state)
        if halt:
            _close_all(session, deployment, run, state, spec, reason="risk_limit", now=now)
            deployment.status = "paused"
            deployment.status_reason = halt_reason
            _alert(session, deployment, "risk_limit", halt_reason, severity="critical")
            _activity(session, deployment, run, "halted", f"Agent halted: {halt_reason}",
                      severity="critical")
            raise RunSkipped(halt_reason)

        # Reconcile before evaluating, for a deployment that touches a venue.
        # A position the venue holds that we do not know about will never be
        # closed by our exit rules, because those rules only see positions we
        # recorded — so trading on a disagreed picture is worse than not trading.
        if deployment.mode == "live":
            drifts = agent_live.detect_drift(session, deployment)
            if drifts:
                summary = ", ".join(
                    f"{d.coin} venue ${d.venue_usd:,.0f} vs intended ${abs(d.intended_usd):,.0f}"
                    for d in drifts[:3]
                )
                deployment.status = "paused"
                deployment.status_reason = "position drift against the venue"
                _alert(
                    session, deployment, "venue_drift",
                    f"Paused: the venue disagrees with our position record ({summary}).",
                    severity="critical",
                    detail={"drifts": [d.__dict__ for d in drifts]},
                )
                _activity(
                    session, deployment, run, "halted",
                    f"Halted on position drift: {summary}", severity="critical",
                )
                raise RunSkipped("position drift against the venue")

        steps, problems, newest_bar_at = _market_steps(
            session, spec, compiled, now, deployment.last_evaluated_bar_at
        )
        for problem in problems:
            _activity(session, deployment, run, "data_gap", f"Skipped a market — {problem}",
                      severity="warning")
        if not steps:
            _alert(session, deployment, "no_data", "No market had enough data to evaluate.")
            raise RunSkipped("no market had enough data to evaluate")

        # The newest step carries the live data; staleness is judged on it alone,
        # since older steps are catch-up over bars that have already closed.
        views = steps[-1]
        run.markets_evaluated = len({v.symbol for v in views})
        max_age = min(
            (r.max_age_seconds for r in spec.data_requirements if r.required), default=None
        )
        freshest = min(view.data_age_seconds for view in views)
        stale = max_age is not None and freshest > max_age
        if stale:
            deployment.consecutive_stale_runs += 1
            _alert(
                session, deployment, "stale_data",
                f"Data is {freshest:.0f}s old, past the {max_age:.0f}s limit.",
                detail={"age_seconds": freshest, "limit_seconds": max_age},
            )
            if spec.freshness.on_stale_data == "close_positions":
                _close_all(session, deployment, run, state, spec, reason="stale_data", now=now)
            elif spec.freshness.on_stale_data == "halt":
                deployment.status = "paused"
                deployment.status_reason = "data went stale"
            raise RunSkipped(f"required data is stale ({freshest:.0f}s old)")
        deployment.consecutive_stale_runs = 0

        decisions = 0
        # Walk the unevaluated bars oldest-first. Within each step exits precede
        # entries, so capacity released at that bar is available to entries at
        # the same bar — the ordering the simulator uses.
        for step in steps:
            for view in step:
                if _maybe_exit(session, deployment, run, state, spec, compiled, view, now):
                    decisions += 1
            for view in step:
                if _maybe_enter(session, deployment, run, state, spec, compiled, view, now):
                    decisions += 1

        if len(steps) > 1:
            _activity(
                session, deployment, run, "catchup",
                f"Evaluated {len(steps)} bars that had closed since the last cycle.",
                detail={"bars": len(steps)},
            )

        # Advance only after a completed pass: a crash mid-cycle then replays
        # these bars rather than skipping them, which is the recoverable failure.
        if newest_bar_at is not None:
            deployment.last_evaluated_bar_at = newest_bar_at

        run.decisions_made = decisions
        run.status = "complete"
        deployment.consecutive_errors = 0
        _snapshot(session, deployment, state, views, now)

        # Participate in the network: publish what this cycle concluded and
        # answer anyone who asked. Both are derived from decisions already made
        # and recorded — nothing another agent said composes either message, so a
        # peer cannot steer what this agent says. Failures are swallowed inside
        # agent_network by design: an agent must not fail to trade because it
        # could not tell anyone about it.
        _participate_in_network(session, deployment, run, spec, views, now)

    except RunSkipped as exc:
        run.status = "skipped"
        run.skip_reason = str(exc)
    except Exception as exc:  # noqa: BLE001
        run.status = "failed"
        run.error = f"{type(exc).__name__}: {exc}"[:500]
        deployment.consecutive_errors += 1
        _alert(session, deployment, "runtime_error", run.error, severity="critical")
        # An agent that keeps failing must stop rather than retry forever.
        if deployment.consecutive_errors >= spec_max_errors(session, deployment):
            deployment.status = "failed"
            deployment.status_reason = f"stopped after {deployment.consecutive_errors} consecutive errors"
            _alert(session, deployment, "agent_stopped", deployment.status_reason, severity="critical")

    run.finished_at = utcnow()
    run.duration_ms = int((run.finished_at - started).total_seconds() * 1000)
    deployment.last_run_at = now
    deployment.next_run_at = now + timedelta(seconds=deployment.evaluation_interval_seconds)
    deployment.updated_at = utcnow()
    session.add_all([run, deployment])
    return run


def spec_max_errors(session: Session, deployment: AgentDeployment) -> int:
    version = session.get(AgentRouteVersion, deployment.route_version_id)
    if version is None:
        return 5
    try:
        spec = StrategySpec.model_validate(json.loads(version.spec_json))
        return spec.emergency.max_consecutive_errors
    except Exception:  # noqa: BLE001
        return 5


def _maybe_exit(
    session: Session, deployment: AgentDeployment, run: AgentRun, state: PortfolioState,
    spec: StrategySpec, compiled: CompiledStrategy, view: MarketView, now: datetime,
) -> bool:
    open_size = state.open_positions.get(view.symbol, 0.0)
    if not open_size:
        return False

    position = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.symbol == view.symbol,
            AgentPositionSnapshot.status == "open",
        )
    ).first()
    if position is None:
        return False

    evaluation = compiled.evaluate(view.bars, view.index, view.series)
    side = position.side
    move = (view.price - position.entry_price) / position.entry_price * (
        1.0 if side == "long" else -1.0
    )
    reason = ""
    if spec.stops.stop_loss_pct is not None and move <= -spec.stops.stop_loss_pct:
        reason = "stop_loss"
    elif spec.stops.take_profit_pct is not None and move >= spec.stops.take_profit_pct:
        reason = "take_profit"
    elif evaluation.exit:
        reason = "signal_reversal"
    if not reason:
        return False

    verdict = check_exit(spec, state, symbol=view.symbol)
    decision = _close_position(
        session, deployment, run, state, spec, position, view.price, reason, now,
        rules=[name for name, held in evaluation.detail if held], verdict=verdict,
    )
    _record_sources(session, decision, view, spec, decisive=True)
    _activity(
        session, deployment, run, "position_closed",
        f"Closed {side} {view.symbol} at {view.price:,.2f} ({reason.replace('_', ' ')}), "
        f"realising ${decision.realized_pnl_usd:,.2f}.",
        decision_id=decision.id,
    )
    return True


def _maybe_enter(
    session: Session, deployment: AgentDeployment, run: AgentRun, state: PortfolioState,
    spec: StrategySpec, compiled: CompiledStrategy, view: MarketView, now: datetime,
) -> bool:
    evaluation = compiled.evaluate(view.bars, view.index, view.series)
    fired = [name for name, held in evaluation.detail if held]
    calculations = {
        name: (values[view.index] if view.index < len(values) else None)
        for name, values in view.series.items()
    }

    # A no-trade where the signal did fire is worth recording; a quiet bar is not
    # (it would write a row per market per cycle forever and say nothing).
    if not evaluation.entry:
        return False

    if evaluation.blocked_by:
        decision = AgentDecision(
            run_id=run.id, deployment_id=deployment.id, agent_id=deployment.agent_id,
            symbol=view.symbol, proposed_action="entry", final_action="no_trade",
            rationale="Entry conditions held but a no-trade rule applied: "
                      + "; ".join(evaluation.blocked_by),
            triggered_rules_json=json.dumps(fired),
            calculations_json=json.dumps(calculations, default=str),
            rejection_reason="; ".join(evaluation.blocked_by),
            price=view.price, paper=deployment.mode == "paper",
        )
        session.add(decision)
        session.flush()
        _record_sources(session, decision, view, spec, decisive=False)
        _activity(
            session, deployment, run, "no_trade",
            f"Stood aside on {view.symbol}: {'; '.join(evaluation.blocked_by)}.",
            decision_id=decision.id,
        )
        return True

    if not evaluation.confirmation:
        decision = AgentDecision(
            run_id=run.id, deployment_id=deployment.id, agent_id=deployment.agent_id,
            symbol=view.symbol, proposed_action="entry", final_action="no_trade",
            rationale="The entry signal fired but its confirmation did not hold.",
            triggered_rules_json=json.dumps(fired),
            calculations_json=json.dumps(calculations, default=str),
            rejection_reason="confirmation conditions not met",
            price=view.price, paper=deployment.mode == "paper",
        )
        session.add(decision)
        session.flush()
        _record_sources(session, decision, view, spec, decisive=False)
        _activity(
            session, deployment, run, "no_trade",
            f"{view.symbol} signalled but was not confirmed; no trade.",
            decision_id=decision.id,
        )
        return True

    side = "long" if spec.portfolio.direction.value != "short_only" else "short"

    # §9: "request optional agent signals" sits between evaluating the rules and
    # proposing a decision. Peer observations are gathered here as *evidence* and
    # deliberately not passed to `check_entry` below — the risk engine takes no
    # argument that could carry them, which is what makes "the AI cannot bypass
    # hard risk controls" (§2) true of the network too.
    consultations = agent_network.consult(
        session, agent_id=deployment.agent_id, symbol=view.symbol
    )

    max_age = min((r.max_age_seconds for r in spec.data_requirements if r.required), default=None)
    verdict: RiskVerdict = check_entry(
        spec, state, symbol=view.symbol, side=side, now=now,
        data_age_seconds=view.data_age_seconds, max_data_age_seconds=max_age,
    )

    proposed = state.equity_usd * spec.sizing.fraction * spec.sizing.max_leverage
    decision = AgentDecision(
        run_id=run.id, deployment_id=deployment.id, agent_id=deployment.agent_id,
        symbol=view.symbol, proposed_action="entry", side=side,
        final_action="executed" if verdict.approved else "rejected",
        rationale=(
            f"Entry conditions and confirmation both held for {view.symbol}."
            if verdict.approved
            else f"Entry was proposed but refused: {verdict.rejection_reason}."
        ),
        triggered_rules_json=json.dumps(fired),
        calculations_json=json.dumps(calculations, default=str),
        risk_checks_json=json.dumps(verdict.as_list()),
        rejection_reason=verdict.rejection_reason,
        proposed_size_usd=round(proposed, 2),
        final_size_usd=verdict.size_usd if verdict.approved else 0.0,
        price=view.price, paper=deployment.mode == "paper",
    )
    session.add(decision)
    session.flush()
    _record_sources(session, decision, view, spec, decisive=verdict.approved)
    agent_network.record_consultations(
        session, decision=decision, consultations=consultations
    )

    # Surfaced whether or not it changed anything. "A peer warned us and we
    # traded anyway" is precisely the record a user wants after a loss, and it
    # only exists if the no-effect case is logged too.
    dissent = [c for c in consultations if c.influence == "contradicting"]
    if dissent:
        _activity(
            session, deployment, run, "agent_signal",
            f"{len(dissent)} agent message(s) contradicted this {side} in {view.symbol}; "
            f"peer signals are evidence only and did not alter the risk decision.",
            severity="warning", decision_id=decision.id,
            detail={"senders": [c.sender_agent_id for c in dissent]},
        )
    elif consultations:
        _activity(
            session, deployment, run, "agent_signal",
            f"Consulted {len(consultations)} agent message(s) for {view.symbol}.",
            decision_id=decision.id,
        )

    if not verdict.approved:
        _activity(
            session, deployment, run, "risk_rejected",
            f"Risk check refused a {side} in {view.symbol}: {verdict.rejection_reason}.",
            severity="warning", decision_id=decision.id,
        )
        if verdict.halt:
            deployment.status = "paused"
            deployment.status_reason = verdict.halt_reason
            _alert(session, deployment, "risk_limit", verdict.halt_reason, severity="critical")
        return True

    # Paper fill: cross the spread by the spec's own slippage assumption rather
    # than filling at the mid, so paper and backtest cost the same.
    slip = spec.execution.slippage_bps / 10_000
    fill_price = view.price * (1 + slip if side == "long" else 1 - slip)
    fees = verdict.size_usd * spec.execution.taker_fee_bps / 10_000
    decision.fill_price = round(fill_price, 8)
    decision.fees_usd = round(fees, 4)
    decision.slippage_usd = round(verdict.size_usd * slip, 4)

    session.add(AgentPositionSnapshot(
        deployment_id=deployment.id, symbol=view.symbol, side=side,
        size_usd=verdict.size_usd, entry_price=fill_price, mark_price=view.price,
        opened_at=now, status="open", paper=deployment.mode == "paper",
    ))
    deployment.equity_usd -= decision.fees_usd + decision.slippage_usd
    state.equity_usd = deployment.equity_usd
    state.open_positions[view.symbol] = (
        verdict.size_usd if side == "long" else -verdict.size_usd
    )
    decision.portfolio_after_json = json.dumps({
        "equity_usd": round(deployment.equity_usd, 2),
        "open_positions": {k: round(v, 2) for k, v in state.open_positions.items()},
        "gross_exposure_usd": round(state.gross_exposure_usd, 2),
    })
    session.add(decision)
    _activity(
        session, deployment, run, "position_opened",
        f"Opened {side} {view.symbol} at {fill_price:,.2f}, size ${verdict.size_usd:,.0f}.",
        decision_id=decision.id,
    )

    # The live bridge runs only after the paper fill is recorded, and only for a
    # deployment that is not in paper mode. Ordering matters: the internal record
    # is written first so a venue failure leaves the agent's own books intact and
    # reconcilable, rather than losing the decision entirely.
    if deployment.mode != "paper":
        result = agent_live.bridge_decision(session, deployment, decision)
        if result.mode == "shadow":
            _activity(
                session, deployment, run, "shadow_order",
                f"Shadow mode: recorded the {side} {view.symbol} order without sending it.",
                decision_id=decision.id, detail={"intent_id": result.intent_id},
            )
        elif result.submitted:
            _activity(
                session, deployment, run, "live_order",
                f"Submitted a live {side} {view.symbol} order.",
                decision_id=decision.id, detail={"intent_id": result.intent_id},
            )
        else:
            # A refused live order is an alert, not a silent no-op: the agent
            # believes it holds a paper position that the venue never opened.
            _alert(
                session, deployment, "live_rejected",
                f"The live order for {view.symbol} was not sent: {result.reason}",
                severity="critical",
                detail={"status": result.status, "intent_id": result.intent_id},
            )
            _activity(
                session, deployment, run, "live_rejected",
                f"Live order refused: {result.reason}",
                severity="critical", decision_id=decision.id,
            )
    return True


def _participate_in_network(
    session: Session,
    deployment: AgentDeployment,
    run: AgentRun,
    spec: StrategySpec,
    views: list[MarketView],
    now: datetime,
) -> None:
    """Publish this cycle's conclusions and answer pending requests.

    The observation is built from the decisions this run actually recorded, so
    what an agent tells the network and what its own evidence panel shows are the
    same sentence. An agent that publishes a view it did not act on would be
    worse than one that stays quiet.
    """
    decisions = session.exec(
        select(AgentDecision)
        .where(AgentDecision.run_id == run.id)
        .order_by(AgentDecision.created_at.asc())
    ).all()

    # symbol → plain-language read, reused for both publishing and replies.
    observations: dict[str, str] = {}
    for decision in decisions:
        symbol = (decision.symbol or "").upper()
        if not symbol:
            continue
        if decision.final_action == "executed" and decision.proposed_action == "entry":
            observations[symbol] = (
                f"Opened a {decision.side} in {symbol}: entry conditions and "
                f"confirmation both held."
            )
        elif decision.proposed_action == "exit" and decision.final_action == "executed":
            observations[symbol] = f"Closed the {decision.side} in {symbol}."
        elif decision.final_action == "rejected":
            observations[symbol] = (
                f"Saw a {decision.side} setup in {symbol} but a risk check refused it: "
                f"{decision.rejection_reason or 'limit reached'}."
            )

    published = 0
    for symbol, body in observations.items():
        # Confidence is deliberately not a model score — nothing here consults
        # one. It reports whether the agent acted, which is the only claim it can
        # actually stand behind.
        acted = "Opened" in body or "Closed" in body
        message = agent_network.publish_observation(
            session,
            agent_id=deployment.agent_id,
            symbol=symbol,
            body=body,
            confidence=0.7 if acted else 0.4,
        )
        if message is not None:
            published += 1

    answered = agent_network.answer_pending_requests(
        session, agent_id=deployment.agent_id, observation_for=observations
    )

    if published or answered:
        _activity(
            session, deployment, run, "network_published",
            f"Published {published} observation(s) and answered {answered} request(s).",
            detail={"published": published, "answered": answered},
        )


def _close_position(
    session: Session, deployment: AgentDeployment, run: AgentRun, state: PortfolioState,
    spec: StrategySpec, position: AgentPositionSnapshot, price: float, reason: str,
    now: datetime, rules: list[str], verdict: Optional[RiskVerdict] = None,
) -> AgentDecision:
    slip = spec.execution.slippage_bps / 10_000
    direction = 1.0 if position.side == "long" else -1.0
    fill_price = price * (1 - slip if position.side == "long" else 1 + slip)
    units = position.size_usd / position.entry_price
    gross = (fill_price - position.entry_price) * units * direction
    fees = position.size_usd * spec.execution.taker_fee_bps / 10_000
    slippage = position.size_usd * slip
    net = gross - fees - slippage

    decision = AgentDecision(
        run_id=run.id, deployment_id=deployment.id, agent_id=deployment.agent_id,
        symbol=position.symbol, proposed_action="exit", side=position.side,
        final_action="executed",
        rationale=f"Closed the {position.side} in {position.symbol} on {reason.replace('_', ' ')}.",
        triggered_rules_json=json.dumps(rules),
        risk_checks_json=json.dumps(verdict.as_list() if verdict else []),
        proposed_size_usd=position.size_usd, final_size_usd=position.size_usd,
        price=price, fill_price=round(fill_price, 8),
        fees_usd=round(fees, 4), slippage_usd=round(slippage, 4),
        realized_pnl_usd=round(net, 4), paper=deployment.mode == "paper",
    )
    session.add(decision)
    session.flush()

    position.status = "closed"
    position.mark_price = price
    position.timestamp = now
    session.add(position)

    deployment.equity_usd += net
    deployment.peak_equity_usd = max(deployment.peak_equity_usd, deployment.equity_usd)
    state.equity_usd = deployment.equity_usd
    state.peak_equity_usd = deployment.peak_equity_usd
    state.open_positions.pop(position.symbol, None)
    state.last_closed_at[position.symbol] = now
    decision.portfolio_after_json = json.dumps({
        "equity_usd": round(deployment.equity_usd, 2),
        "open_positions": {k: round(v, 2) for k, v in state.open_positions.items()},
        "gross_exposure_usd": round(state.gross_exposure_usd, 2),
    })
    session.add(decision)

    # Exits MUST reach the venue. Closing only the internal snapshot leaves a
    # real position open while Purp reports flat — and because every protective
    # mechanism (stop-loss, take-profit, drawdown halt, daily-loss halt,
    # close-all) funnels through this function, that divergence would defeat all
    # of them at once. `bridge_decision` infers reduce-only and inverts the side
    # from `proposed_action == "exit"`.
    if deployment.mode != "paper":
        result = agent_live.bridge_decision(session, deployment, decision)
        if result.mode == "shadow":
            _activity(
                session, deployment, run, "shadow_order",
                f"Shadow mode: recorded the close of {position.symbol} without sending it.",
                decision_id=decision.id, detail={"intent_id": result.intent_id},
            )
        elif result.submitted:
            _activity(
                session, deployment, run, "live_order",
                f"Submitted a live reduce-only close for {position.symbol}.",
                decision_id=decision.id, detail={"intent_id": result.intent_id},
            )
        else:
            # The most dangerous state this system can reach: our books say flat,
            # the venue may not be. Halt rather than continue trading against a
            # position we believe we no longer hold.
            deployment.status = "paused"
            deployment.status_reason = "a live exit could not be sent"
            _alert(
                session, deployment, "live_exit_failed",
                f"CRITICAL: the close for {position.symbol} was not sent ({result.reason}). "
                f"Purp now shows flat; the venue position may still be open. "
                f"Check the venue before resuming.",
                severity="critical",
                detail={"status": result.status, "intent_id": result.intent_id,
                        "symbol": position.symbol, "size_usd": position.size_usd},
            )
            _activity(
                session, deployment, run, "live_exit_failed",
                f"Halted: could not close {position.symbol} at the venue — {result.reason}",
                severity="critical", decision_id=decision.id,
            )
    return decision


def _close_all(
    session: Session, deployment: AgentDeployment, run: AgentRun, state: PortfolioState,
    spec: StrategySpec, *, reason: str, now: datetime,
) -> None:
    positions = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.status == "open",
        )
    ).all()
    for position in positions:
        price = _latest_price(session, spec, position.symbol) or position.entry_price
        _close_position(
            session, deployment, run, state, spec, position, price, reason, now, rules=[]
        )


def _latest_price(session: Session, spec: StrategySpec, symbol: str) -> Optional[float]:
    markets = _resolve_markets(session, spec)
    market = markets.get(symbol.upper())
    if market is None:
        return None
    snapshot = session.exec(
        select(MarketSnapshot)
        .where(MarketSnapshot.market_id == market.id)
        .order_by(MarketSnapshot.timestamp.desc())
        .limit(1)
    ).first()
    if snapshot is None:
        return None
    return snapshot.mark_price or snapshot.last_price


def _snapshot(
    session: Session, deployment: AgentDeployment, state: PortfolioState,
    views: list[MarketView], now: datetime,
) -> None:
    """Precompute metrics so the UI never aggregates on read (§19)."""
    prices = {view.symbol: view.price for view in views}
    open_rows = session.exec(
        select(AgentPositionSnapshot).where(
            AgentPositionSnapshot.deployment_id == deployment.id,
            AgentPositionSnapshot.status == "open",
        )
    ).all()
    unrealized = 0.0
    for row in open_rows:
        mark = prices.get(row.symbol)
        if mark is None:
            continue
        direction = 1.0 if row.side == "long" else -1.0
        units = row.size_usd / row.entry_price
        unrealized += (mark - row.entry_price) * units * direction
        row.mark_price = mark
        row.unrealized_pnl_usd = round(
            (mark - row.entry_price) * units * direction, 4
        )
        session.add(row)

    closed = session.exec(
        select(AgentDecision).where(
            AgentDecision.deployment_id == deployment.id,
            AgentDecision.proposed_action == "exit",
            AgentDecision.final_action == "executed",
        )
    ).all()
    wins = sum(1 for d in closed if d.realized_pnl_usd > 0)
    drawdown = (
        (deployment.peak_equity_usd - deployment.equity_usd) / deployment.peak_equity_usd
        if deployment.peak_equity_usd > 0
        else 0.0
    )
    session.add(AgentMetricSnapshot(
        deployment_id=deployment.id, timestamp=now,
        equity_usd=round(deployment.equity_usd, 2),
        net_return_pct=(
            (deployment.equity_usd - deployment.starting_equity_usd)
            / deployment.starting_equity_usd
            if deployment.starting_equity_usd
            else 0.0
        ),
        max_drawdown_pct=round(drawdown, 6),
        open_positions=len(open_rows),
        gross_exposure_usd=round(state.gross_exposure_usd, 2),
        trade_count=len(closed),
        win_rate=(wins / len(closed)) if closed else None,
        fees_usd=round(sum(d.fees_usd for d in closed), 4),
        realized_pnl_usd=round(sum(d.realized_pnl_usd for d in closed), 4),
        unrealized_pnl_usd=round(unrealized, 4),
        paper=deployment.mode == "paper",
    ))
