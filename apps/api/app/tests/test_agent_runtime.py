"""The paper runtime: decisions, risk enforcement, evidence and lifecycle.

The risk tests are the important ones. The whole design rests on the claim that
no strategy — however it was generated — can exceed the limits the user set, so
each limit gets a test that proves it actually binds at execution time rather
than only at approval time.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import (
    AgentActivityEvent, AgentAlert, AgentDecision, AgentDeployment, AgentMetricSnapshot,
    AgentPositionSnapshot, AgentRoute, AgentRouteVersion, AgentRun, DecisionSource, Market,
    MarketSnapshot, StrategyAgent, Venue,
)
from app.schemas.strategy_spec import (
    Comparator, Condition, ConditionGroup, DataRequirement, DataSource, Direction,
    ExecutionConstraints, Indicator, IndicatorKind, NoTradeRule, Operand,
    PortfolioConstraints, PositionSizing, StopRules, StrategySpec, Timeframe, Universe,
)
from app.services import agent_runtime, evidence
from app.services.agent_risk import PortfolioState, check_entry, should_halt
from app.services.strategy_compiler import spec_hash

OWNER = "0x" + "d" * 40
# Anchored to now, not a fixed date: the runtime refuses stale data, so a
# fixed past date would make every fixture permanently unfresh.
START = datetime.now(timezone.utc) - timedelta(hours=80)


def always_enter_spec(**overrides) -> StrategySpec:
    """A spec that enters whenever price is above a trivially-low constant."""
    base = dict(
        thesis="enter whenever the market is above a floor",
        universe=Universe(symbols=["ETH"], max_markets=1),
        data_requirements=[
            DataRequirement(source=DataSource.market_price, timeframe=Timeframe.h1,
                            max_age_seconds=86_400),
        ],
        indicators=[
            Indicator(name="ma3", kind=IndicatorKind.sma, source=DataSource.market_price, period=3)
        ],
        entry=ConditionGroup(conditions=[Condition(
            left=Operand(field_ref=DataSource.market_price),
            comparator=Comparator.gt, right=Operand(constant=1.0),
        )]),
        exit=ConditionGroup(conditions=[Condition(
            left=Operand(field_ref=DataSource.market_price),
            comparator=Comparator.lt, right=Operand(constant=1.0),
        )]),
        execution=ExecutionConstraints(taker_fee_bps=4.5, slippage_bps=5.0, apply_funding=False),
        portfolio=PortfolioConstraints(direction=Direction.long_only,
                                       max_position_per_market=0.25),
        sizing=PositionSizing(fraction=0.1, max_leverage=1.0),
    )
    base.update(overrides)
    return StrategySpec(**base)


@pytest.fixture()
def env():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add(venue)
        session.commit()
        session.refresh(venue)
        for base in ("ETH", "BTC"):
            market = Market(venue_id=venue.id, symbol=f"{base}-USD", base_asset=base)
            session.add(market)
            session.commit()
            session.refresh(market)
            price = 3000.0 if base == "ETH" else 60000.0
            for i in range(80):
                price *= 1 + 0.004 * math.sin(i / 9.0) + 0.0006
                session.add(MarketSnapshot(
                    market_id=market.id, timestamp=START + timedelta(hours=i),
                    mark_price=price, funding_rate=0.0001, open_interest=1e7,
                ))
        session.commit()
        yield session, engine


def deploy(session, spec: StrategySpec, *, equity: float = 10_000.0) -> AgentDeployment:
    agent = StrategyAgent(owner_address=OWNER, goal_text="test", status="ready")
    session.add(agent)
    session.commit()
    session.refresh(agent)
    route = AgentRoute(agent_id=agent.id, label="Route A", thesis=spec.thesis)
    session.add(route)
    session.commit()
    session.refresh(route)
    version = AgentRouteVersion(
        route_id=route.id, version=1,
        spec_json=json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":")),
        spec_hash=spec_hash(spec), approved_at=datetime.now(timezone.utc), approved_by=OWNER,
    )
    session.add(version)
    session.commit()
    session.refresh(version)
    deployment = AgentDeployment(
        agent_id=agent.id, route_version_id=version.id, spec_hash=version.spec_hash,
        owner_address=OWNER, mode="paper", starting_equity_usd=equity, equity_usd=equity,
        peak_equity_usd=equity, day_start_equity_usd=equity,
        day_started_on=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    )
    session.add(deployment)
    session.commit()
    session.refresh(deployment)
    return deployment


# ---- The cycle ---------------------------------------------------------------


def test_a_cycle_opens_a_position_and_records_a_decision(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    run = agent_runtime.run_once(session, deployment)
    session.commit()

    assert run.status == "complete"
    assert run.decisions_made == 1
    decision = session.exec(select(AgentDecision)).first()
    assert decision.final_action == "executed"
    assert decision.proposed_action == "entry"
    assert decision.paper is True
    assert decision.fill_price and decision.fees_usd > 0
    positions = session.exec(
        select(AgentPositionSnapshot).where(AgentPositionSnapshot.status == "open")
    ).all()
    assert len(positions) == 1 and positions[0].symbol == "ETH"


def test_paper_fills_cross_the_spread_like_the_backtest(env):
    session, _ = env
    spec = always_enter_spec()
    deployment = deploy(session, spec)
    agent_runtime.run_once(session, deployment)
    session.commit()
    decision = session.exec(select(AgentDecision)).first()
    # A long fills above the mark by exactly the spec's own slippage assumption,
    # so paper trading and the backtest cost the same.
    expected = decision.price * (1 + spec.execution.slippage_bps / 10_000)
    assert decision.fill_price == pytest.approx(expected, rel=1e-9)


def test_a_second_cycle_does_not_reopen_the_same_position(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    agent_runtime.run_once(session, deployment)
    session.commit()
    open_rows = session.exec(
        select(AgentPositionSnapshot).where(AgentPositionSnapshot.status == "open")
    ).all()
    assert len(open_rows) == 1, "an already-open market was entered twice"


def test_metrics_are_precomputed_each_cycle(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    metric = session.exec(select(AgentMetricSnapshot)).first()
    assert metric is not None
    assert metric.open_positions == 1
    assert metric.gross_exposure_usd > 0
    assert metric.paper is True


def test_activity_is_written_in_plain_language(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    events = session.exec(select(AgentActivityEvent)).all()
    assert any(e.kind == "position_opened" for e in events)
    summary = next(e.summary for e in events if e.kind == "position_opened")
    assert "Opened long ETH" in summary
    # An activity summary is evidence-backed prose, not a JSON dump.
    assert "{" not in summary


# ---- Risk enforcement --------------------------------------------------------


def test_max_concurrent_positions_binds(env):
    session, _ = env
    spec = always_enter_spec(
        universe=Universe(symbols=["ETH", "BTC"], max_markets=2),
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_concurrent_positions=1,
        ),
    )
    deployment = deploy(session, spec)
    agent_runtime.run_once(session, deployment)
    session.commit()

    open_rows = session.exec(
        select(AgentPositionSnapshot).where(AgentPositionSnapshot.status == "open")
    ).all()
    assert len(open_rows) == 1
    rejected = session.exec(
        select(AgentDecision).where(AgentDecision.final_action == "rejected")
    ).all()
    assert rejected, "the second market should have been refused, not silently dropped"
    assert "maximum" in rejected[0].rejection_reason


def test_gross_exposure_reduces_rather_than_rejects(env):
    """A constrained order should still trade, at a permitted size."""
    state = PortfolioState(
        equity_usd=10_000.0, day_start_equity_usd=10_000.0, peak_equity_usd=10_000.0,
        open_positions={"BTC": 4_000.0},
    )
    spec = always_enter_spec(
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_gross_exposure=0.5, max_concurrent_positions=5,
        ),
        sizing=PositionSizing(fraction=0.25, max_leverage=1.0),
    )
    verdict = check_entry(
        spec, state, symbol="ETH", side="long", now=datetime.now(timezone.utc)
    )
    assert verdict.approved
    # Cap is $5,000 gross, $4,000 already open, so exactly $1,000 of headroom.
    assert verdict.size_usd == pytest.approx(1_000.0)
    assert any(c.name == "size_reduced" for c in verdict.checks)


def test_daily_loss_limit_halts_and_closes(env):
    session, _ = env
    spec = always_enter_spec(
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_daily_loss_pct=0.02,
        ),
    )
    deployment = deploy(session, spec)
    agent_runtime.run_once(session, deployment)
    session.commit()

    # Simulate a losing day, then run again.
    deployment.equity_usd = deployment.day_start_equity_usd * 0.90
    session.add(deployment)
    session.commit()
    run = agent_runtime.run_once(session, deployment)
    session.commit()

    assert run.status == "skipped"
    assert "daily loss" in run.skip_reason
    assert deployment.status == "paused"
    assert not session.exec(
        select(AgentPositionSnapshot).where(AgentPositionSnapshot.status == "open")
    ).all(), "a halted agent must not be left holding positions"
    alerts = session.exec(select(AgentAlert)).all()
    assert any(a.alert_type == "risk_limit" and a.severity == "critical" for a in alerts)


def test_drawdown_limit_halts(env):
    session, _ = env
    spec = always_enter_spec(
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_drawdown_pct=0.10, max_daily_loss_pct=0.9,
        ),
    )
    deployment = deploy(session, spec)
    deployment.peak_equity_usd = 20_000.0  # equity is 10k, so a 50% drawdown
    session.add(deployment)
    session.commit()
    run = agent_runtime.run_once(session, deployment)
    session.commit()
    assert run.status == "skipped" and "drawdown" in run.skip_reason
    assert deployment.status == "paused"


def test_short_is_refused_under_long_only(env):
    spec = always_enter_spec(
        portfolio=PortfolioConstraints(direction=Direction.long_only,
                                       max_position_per_market=0.25),
    )
    state = PortfolioState(10_000.0, 10_000.0, 10_000.0)
    verdict = check_entry(spec, state, symbol="ETH", side="short",
                          now=datetime.now(timezone.utc))
    assert not verdict.approved and "not permitted" in verdict.rejection_reason


def test_stale_data_is_refused(env):
    spec = always_enter_spec()
    state = PortfolioState(10_000.0, 10_000.0, 10_000.0)
    verdict = check_entry(
        spec, state, symbol="ETH", side="long", now=datetime.now(timezone.utc),
        data_age_seconds=9_999, max_data_age_seconds=3_600,
    )
    assert not verdict.approved and "stale" in verdict.rejection_reason


def test_cooldown_blocks_immediate_reentry(env):
    now = datetime.now(timezone.utc)
    spec = always_enter_spec(
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            cooldown_seconds=3600,
        ),
    )
    state = PortfolioState(10_000.0, 10_000.0, 10_000.0,
                           last_closed_at={"ETH": now - timedelta(minutes=5)})
    verdict = check_entry(spec, state, symbol="ETH", side="long", now=now)
    assert not verdict.approved and "cooldown" in verdict.rejection_reason


def test_a_tampered_spec_hash_refuses_to_trade(env):
    """The running agent evaluates exactly the bytes that were approved."""
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    deployment.spec_hash = "0" * 64
    session.add(deployment)
    session.commit()
    run = agent_runtime.run_once(session, deployment)
    session.commit()
    assert run.status == "skipped"
    assert "no longer matches" in run.skip_reason
    assert not session.exec(select(AgentPositionSnapshot)).all()


def test_no_trade_rules_are_recorded_not_silently_skipped(env):
    session, _ = env
    spec = always_enter_spec(no_trade_rules=[NoTradeRule(
        reason="standing aside for the test",
        condition=ConditionGroup(conditions=[Condition(
            left=Operand(field_ref=DataSource.market_price),
            comparator=Comparator.gt, right=Operand(constant=1.0),
        )]),
    )])
    deployment = deploy(session, spec)
    agent_runtime.run_once(session, deployment)
    session.commit()

    decision = session.exec(select(AgentDecision)).first()
    assert decision.final_action == "no_trade"
    assert "standing aside for the test" in decision.rejection_reason
    # A no-trade where an opportunity was refused is the most valuable record.
    assert not session.exec(select(AgentPositionSnapshot)).all()


# ---- Evidence ----------------------------------------------------------------


def test_a_decision_links_to_the_evidence_it_used(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()

    decision = session.exec(select(AgentDecision)).first()
    links = session.exec(
        select(DecisionSource).where(DecisionSource.decision_id == decision.id)
    ).all()
    assert links, "a decision with no recorded evidence is unauditable"
    link = links[0]
    assert link.observed_value and link.observed_at is not None
    assert link.age_seconds is not None
    assert link.influence in {"decisive", "supporting", "context", "contradicting"}


def test_evidence_payload_answers_the_four_questions(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    decision = session.exec(select(AgentDecision)).first()

    payload = evidence.decision_evidence(session, decision)
    assert payload["decision"]["symbol"] == "ETH"
    assert payload["triggered_rules"]          # what fired
    assert payload["calculations"]             # the values it fired on
    assert payload["risk_checks"]              # what was checked
    assert payload["sources"]                  # where it came from
    assert all("freshness" in s for s in payload["sources"])  # how old it was


def test_explanation_without_a_provider_is_deterministic_and_factual(env):
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    decision = session.exec(select(AgentDecision)).first()
    agent = session.get(StrategyAgent, decision.agent_id)

    result = evidence.explain_decision(session, agent, decision)
    assert result["source"] == "deterministic"
    assert "Opened a long position in ETH" in result["explanation"]
    assert result["grounded_in"] > 0


def test_a_rejection_explains_what_stopped_it(env):
    session, _ = env
    spec = always_enter_spec(
        universe=Universe(symbols=["ETH", "BTC"], max_markets=2),
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_concurrent_positions=1,
        ),
    )
    deployment = deploy(session, spec)
    agent_runtime.run_once(session, deployment)
    session.commit()

    rejected = session.exec(
        select(AgentDecision).where(AgentDecision.final_action == "rejected")
    ).first()
    agent = session.get(StrategyAgent, rejected.agent_id)
    result = evidence.explain_decision(session, agent, rejected)
    assert "refused" in result["explanation"]
    assert "maximum" in result["explanation"]


# ---- Worker ------------------------------------------------------------------


def test_claiming_a_deployment_prevents_a_second_worker_taking_it(env):
    """The claim is what stops two workers doubling an agent's positions."""
    from app.jobs.agent_worker import claim_due

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    now = datetime.now(timezone.utc)
    deployment.next_run_at = now - timedelta(seconds=1)
    session.add(deployment)
    session.commit()

    first = claim_due(session, now, limit=10)
    second = claim_due(session, now, limit=10)
    assert first == [deployment.id]
    assert second == [], "the same slot was claimed twice"


def test_a_paused_deployment_is_not_claimed(env):
    from app.jobs.agent_worker import claim_due

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    deployment.status = "paused"
    deployment.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    session.add(deployment)
    session.commit()
    assert claim_due(session, datetime.now(timezone.utc), limit=10) == []


def test_the_day_boundary_resets_the_daily_loss_baseline(env):
    """Otherwise "daily" silently becomes "all-time" after the first bad day."""
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    deployment.day_started_on = "2020-01-01"
    deployment.equity_usd = 9_000.0
    session.add(deployment)
    session.commit()

    agent_runtime._roll_day_boundary(deployment, datetime.now(timezone.utc))
    assert deployment.day_start_equity_usd == 9_000.0
    assert deployment.day_started_on == datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_should_halt_fires_even_on_a_quiet_cycle(env):
    """A breach must stop the agent on a cycle where nothing wanted to trade.

    Peak equals current equity here so there is no drawdown, isolating the
    daily-loss path — otherwise the drawdown check fires first and the test
    would pass without ever exercising it.
    """
    spec = always_enter_spec()
    breached = PortfolioState(
        equity_usd=9_000.0, day_start_equity_usd=10_000.0, peak_equity_usd=9_000.0
    )
    halt, reason = should_halt(spec, breached)
    assert halt and "daily loss" in reason

    drawn_down = PortfolioState(
        equity_usd=5_000.0, day_start_equity_usd=5_000.0, peak_equity_usd=10_000.0
    )
    halt, reason = should_halt(spec, drawn_down)
    assert halt and "drawdown" in reason


# ---- Retention ---------------------------------------------------------------


def test_runtime_retention_prunes_history_but_keeps_live_state(env):
    """These tables are the Launchpad's version of market_alerts.

    Derived, append-only, written every cycle, and only the newest page is read.
    Unbounded they would refill the volume; the prune must still never touch an
    open position or leave orphaned evidence behind.
    """
    from app.services.retention import prune_agent_runtime

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()

    decision = session.exec(select(AgentDecision)).first()
    assert session.exec(
        select(DecisionSource).where(DecisionSource.decision_id == decision.id)
    ).all()

    # Age everything past the window.
    old = datetime.now(timezone.utc) - timedelta(days=400)
    for row in session.exec(select(AgentDecision)).all():
        row.created_at = old
        session.add(row)
    for row in session.exec(select(AgentRun)).all():
        row.started_at = old  # a run is dated by when it started, not created_at
        session.add(row)
    for row in session.exec(select(AgentActivityEvent)).all():
        row.created_at = old
        session.add(row)
    for row in session.exec(select(AgentMetricSnapshot)).all():
        row.timestamp = old
        session.add(row)
    session.commit()

    removed = prune_agent_runtime(session, keep_days=30, metric_keep_days=120)
    assert removed > 0
    assert session.exec(select(AgentDecision)).all() == []
    # Evidence must not outlive the decision it points at.
    assert session.exec(select(DecisionSource)).all() == []
    assert session.exec(select(AgentActivityEvent)).all() == []
    # Live state survives: the open position and the deployment itself.
    assert session.exec(
        select(AgentPositionSnapshot).where(AgentPositionSnapshot.status == "open")
    ).all()
    assert session.get(AgentDeployment, deployment.id) is not None


def test_retention_is_a_no_op_when_disabled(env):
    from app.services.retention import prune_agent_runtime

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    assert prune_agent_runtime(session, keep_days=0) == 0
    assert session.exec(select(AgentDecision)).all()


def test_two_keyless_deployments_do_not_collide(env):
    """The unique index is on (agent_id, idempotency_key).

    Two deployments created without a client key both stored "" and violated it,
    surfacing as a 500 rather than a second deployment.
    """
    from uuid import uuid4

    session, _ = env
    first = deploy(session, always_enter_spec())
    second = AgentDeployment(
        agent_id=first.agent_id, route_version_id=first.route_version_id,
        spec_hash=first.spec_hash, owner_address=OWNER, idempotency_key=uuid4().hex,
        mode="paper", starting_equity_usd=10_000, equity_usd=10_000,
        peak_equity_usd=10_000, day_start_equity_usd=10_000,
        day_started_on=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    )
    session.add(second)
    session.commit()  # must not raise
    assert second.id != first.id


def test_two_manual_runs_in_the_same_second_both_record(env):
    """Manual runs are deliberate extra evaluations, not duplicate slots.

    Keying them on whole seconds made two clicks collide on the unique index.
    """
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    now = datetime.now(timezone.utc)
    first = agent_runtime.run_once(session, deployment, trigger="manual", now=now)
    session.commit()
    second = agent_runtime.run_once(session, deployment, trigger="manual", now=now)
    session.commit()
    assert first.id != second.id
    assert first.idempotency_key != second.idempotency_key


def test_a_scheduled_slot_cannot_be_evaluated_twice(env):
    """The scheduled key still dedupes: re-running the same slot must collide."""
    import pytest as _pytest
    from sqlalchemy.exc import IntegrityError

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    slot = datetime.now(timezone.utc)
    deployment.next_run_at = slot
    session.add(deployment)
    session.commit()

    agent_runtime.run_once(session, deployment, trigger="scheduled", now=slot)
    session.commit()
    deployment.next_run_at = slot  # pretend the claim never advanced
    session.add(deployment)
    session.commit()
    with _pytest.raises(IntegrityError):
        agent_runtime.run_once(session, deployment, trigger="scheduled", now=slot)
        session.commit()
    session.rollback()


def test_a_passing_duplicate_check_does_not_read_as_a_failure(env):
    """The detail line must agree with the tick it sits next to."""
    spec = always_enter_spec()
    empty = PortfolioState(10_000.0, 10_000.0, 10_000.0)
    verdict = check_entry(spec, empty, symbol="ETH", side="long",
                          now=datetime.now(timezone.utc))
    check = next(c for c in verdict.checks if c.name == "no_duplicate_position")
    assert check.passed and check.detail == "no open position in ETH"

    held = PortfolioState(10_000.0, 10_000.0, 10_000.0, open_positions={"ETH": 500.0})
    verdict = check_entry(spec, held, symbol="ETH", side="long",
                          now=datetime.now(timezone.utc))
    check = next(c for c in verdict.checks if c.name == "no_duplicate_position")
    assert not check.passed and check.detail == "ETH already open"


# ---- Skipped-bar catch-up ----------------------------------------------------
#
# The cycle used to evaluate only the newest bar. Whenever the evaluation
# interval was longer than the bar timeframe, every intermediate bar went
# unseen — which presents to a user as "this strategy rarely trades" rather than
# as a defect. These tests pin the corrected behaviour.


def test_first_cycle_evaluates_only_the_newest_bar(env):
    """A new deployment must not replay all of history as if it were live."""
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    assert deployment.last_evaluated_bar_at is None

    run = agent_runtime.run_once(session, deployment)
    session.commit()

    assert run.status == "complete"
    # One entry, not eighty.
    assert run.decisions_made == 1
    assert deployment.last_evaluated_bar_at is not None


def test_second_cycle_evaluates_every_bar_that_closed_since(env):
    """The regression this fix exists for.

    Rewinding the watermark simulates bars closing between two cycles. Before
    the fix the runtime saw only the newest one and produced a single decision
    no matter how many bars had passed.
    """
    session, _ = env
    spec = always_enter_spec(
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_concurrent_positions=1,
        ),
    )
    deployment = deploy(session, spec)
    agent_runtime.run_once(session, deployment)
    session.commit()

    # Pretend the last cycle ran ten bars ago.
    deployment.last_evaluated_bar_at = START + timedelta(hours=69)
    session.add(deployment)
    session.commit()

    before = len(session.exec(select(AgentDecision)).all())
    run = agent_runtime.run_once(session, deployment, trigger="manual")
    session.commit()
    after = len(session.exec(select(AgentDecision)).all())

    assert run.status == "complete"
    # Each unevaluated bar is now considered. The duplicate-position rule means
    # most become recorded rejections rather than fills, which is the point:
    # before the fix they were not recorded at all.
    assert after - before > 1, "intermediate bars were still skipped"

    catchup = session.exec(
        select(AgentActivityEvent).where(AgentActivityEvent.kind == "catchup")
    ).all()
    assert catchup, "a multi-bar cycle should say so in the activity feed"


def test_catchup_bars_are_not_rejected_as_stale(env):
    """A bar that closed hours ago was fresh when it closed.

    Charging catch-up bars the replay delay would reject every one of them and
    silently reintroduce the gap, so freshness is measured against the following
    bar rather than the wall clock.
    """
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()

    deployment.last_evaluated_bar_at = START + timedelta(hours=60)
    session.add(deployment)
    session.commit()

    steps, _problems, newest = agent_runtime._market_steps(
        session,
        always_enter_spec(),
        agent_runtime.compile_spec(always_enter_spec()),
        datetime.now(timezone.utc),
        deployment.last_evaluated_bar_at,
    )
    assert len(steps) > 1
    # Every step except the last is judged against its successor: one bar
    # period, not the hours since it closed.
    for step in steps[:-1]:
        for view in step:
            assert view.data_age_seconds <= 3600 + 1


def test_catchup_is_bounded_so_one_cycle_cannot_stall_the_worker(env, monkeypatch):
    """A long-paused deployment must not try to replay everything at once."""
    session, _ = env
    monkeypatch.setattr(agent_runtime, "MAX_CATCHUP_BARS", 5)
    deployment = deploy(session, always_enter_spec())

    steps, problems, _newest = agent_runtime._market_steps(
        session,
        always_enter_spec(),
        agent_runtime.compile_spec(always_enter_spec()),
        datetime.now(timezone.utc),
        START,
    )
    assert len(steps) <= 5
    assert any("too far behind" in p for p in problems), "truncation must be reported"


def test_watermark_only_advances_after_a_completed_pass(env):
    """A crash mid-cycle should replay those bars, never skip them."""
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    watermark = deployment.last_evaluated_bar_at

    deployment.last_evaluated_bar_at = START + timedelta(hours=70)
    session.add(deployment)
    session.commit()

    def boom(*args, **kwargs):
        raise RuntimeError("venue exploded")

    original = agent_runtime._maybe_enter
    agent_runtime._maybe_enter = boom
    try:
        run = agent_runtime.run_once(session, deployment, trigger="manual")
        session.commit()
    finally:
        agent_runtime._maybe_enter = original

    assert run.status == "failed"
    # Still at the rewound point: the failed bars will be retried.
    # Normalised through `_aware` because SQLite hands back naive datetimes.
    assert agent_runtime._aware(deployment.last_evaluated_bar_at) == START + timedelta(hours=70)
    assert agent_runtime._aware(deployment.last_evaluated_bar_at) != agent_runtime._aware(watermark)
