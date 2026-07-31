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


def test_a_paper_cycle_archives_instead_of_trading(env):
    """Plan 1 (live-trading program) removed forward simulation. A paper
    deployment's next cycle archives it (status ``stopped``) and trades nothing;
    the retirement is announced through the same alert/activity plumbing every
    other lifecycle event uses. This is the canonical successor to the old
    "a cycle opens a position" test — the safe non-trading state.
    """
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    run = agent_runtime.run_once(session, deployment)
    session.commit()

    assert run.status == "skipped"
    assert "forward simulation removed" in run.skip_reason
    assert deployment.status == "stopped"
    assert "archived" in deployment.status_reason
    # Nothing executed: no decision, no position.
    assert session.exec(select(AgentDecision)).all() == []
    assert session.exec(
        select(AgentPositionSnapshot).where(AgentPositionSnapshot.status == "open")
    ).all() == []
    # The retirement is surfaced as an alert and as plain-language activity.
    alerts = session.exec(select(AgentAlert)).all()
    assert any(a.alert_type == "simulation_retired" for a in alerts)
    events = session.exec(select(AgentActivityEvent)).all()
    assert any(e.kind == "archived" for e in events)
    summary = next(e.summary for e in events if e.kind == "archived")
    # An activity summary is plain prose, not a JSON dump.
    assert "{" not in summary


# ---- Risk enforcement --------------------------------------------------------


def test_max_concurrent_positions_binds(env):
    """The concurrency cap refuses an entry once the limit is already held.

    Proven directly on the pure risk function: the runtime no longer opens the
    first position (Plan 1 archives paper deployments before any evaluation), so
    the binding is exercised on ``check_entry`` with a portfolio already at the
    limit — the risk rejection that must occur before execution regardless.
    """
    spec = always_enter_spec(
        universe=Universe(symbols=["ETH", "BTC"], max_markets=2),
        portfolio=PortfolioConstraints(
            direction=Direction.long_only, max_position_per_market=0.25,
            max_concurrent_positions=1,
        ),
    )
    state = PortfolioState(
        equity_usd=10_000.0, day_start_equity_usd=10_000.0, peak_equity_usd=10_000.0,
        open_positions={"BTC": 2_000.0},
    )
    verdict = check_entry(
        spec, state, symbol="ETH", side="long", now=datetime.now(timezone.utc)
    )
    assert not verdict.approved, "a second market must be refused at the concurrency cap"
    assert "maximum" in verdict.rejection_reason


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


# The runtime-level halt-and-close tests were removed: Plan 1 archives paper
# deployments and pauses live ones before any halt/close path is reached, so the
# runtime enforcement is unreachable. The halt calculation itself (the retained
# safety property) is proven directly on ``should_halt`` in
# ``test_should_halt_fires_even_on_a_quiet_cycle`` below.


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


# The tampered-spec-hash, no-trade-recording and decision-evidence tests were
# removed: all four exercised the per-decision trading path, which Plan 1 no
# longer reaches (a paper deployment archives before evaluation, so it records
# no decisions and no evidence). The spec-hash guard, no-trade recording and the
# evidence/explanation surfaces remain in the runtime for Plan 2, but there is no
# decision for them to operate on while forward execution is disabled.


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
    Unbounded they would refill the volume; the prune must still never touch the
    deployment row (live state). A Plan 1 archival cycle writes a run, an
    activity event and an alert — the append-only rows the prune must age out.
    """
    from app.services.retention import prune_agent_runtime

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)  # archives; writes run + activity + alert
    session.commit()

    assert session.exec(select(AgentRun)).all()
    assert session.exec(select(AgentActivityEvent)).all()

    # Age the append-only rows past the window.
    old = datetime.now(timezone.utc) - timedelta(days=400)
    for row in session.exec(select(AgentRun)).all():
        row.started_at = old  # a run is dated by when it started, not created_at
        session.add(row)
    for row in session.exec(select(AgentActivityEvent)).all():
        row.created_at = old
        session.add(row)
    for row in session.exec(select(AgentAlert)).all():
        row.created_at = old
        session.add(row)
    session.commit()

    removed = prune_agent_runtime(session, keep_days=30, metric_keep_days=120)
    assert removed > 0
    assert session.exec(select(AgentRun)).all() == []
    assert session.exec(select(AgentActivityEvent)).all() == []
    # Live state survives: the deployment itself.
    assert session.get(AgentDeployment, deployment.id) is not None


def test_retention_is_a_no_op_when_disabled(env):
    from app.services.retention import prune_agent_runtime

    session, _ = env
    deployment = deploy(session, always_enter_spec())
    agent_runtime.run_once(session, deployment)
    session.commit()
    assert session.exec(select(AgentRun)).all()
    assert prune_agent_runtime(session, keep_days=0) == 0
    assert session.exec(select(AgentRun)).all()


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
    """A new deployment must not replay all of history as if it were live.

    Proven on the pure grouping function ``_market_steps``: with no watermark
    (``since=None``) only the newest bar becomes an evaluation step, so a fresh
    deployment considers one bar rather than the whole eighty-bar history. (The
    old runtime-level assertion is unavailable in Plan 1, since a paper cycle
    archives before it evaluates.)
    """
    session, _ = env
    spec = always_enter_spec()
    compiled = agent_runtime.compile_spec(spec)
    steps, _problems, newest = agent_runtime._market_steps(
        session, spec, compiled, datetime.now(timezone.utc), None
    )
    assert len(steps) == 1  # the newest bar only, not eighty
    assert newest is not None


# The second-cycle catch-up regression test was removed: it asserted per-bar
# decisions and a "catchup" activity event, both of which require the trading
# path Plan 1 no longer reaches. The retained pure behaviour — that a rewound
# watermark yields more than one evaluation step — is covered directly on
# ``_market_steps`` in ``test_catchup_bars_are_not_rejected_as_stale`` below.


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


def test_a_skipped_cycle_does_not_advance_the_watermark(env):
    """The watermark advances only after a completed evaluation pass.

    A cycle that does not complete — here a paper deployment archiving, in the
    old runtime a crash mid-cycle — must leave the watermark untouched, so the
    unevaluated bars are retried rather than silently skipped.
    """
    session, _ = env
    deployment = deploy(session, always_enter_spec())
    deployment.last_evaluated_bar_at = START + timedelta(hours=70)
    session.add(deployment)
    session.commit()

    run = agent_runtime.run_once(session, deployment)
    session.commit()

    assert run.status == "skipped"
    # Still at the rewound point: a non-completing cycle never advances it.
    # Normalised through `_aware` because SQLite hands back naive datetimes.
    assert agent_runtime._aware(deployment.last_evaluated_bar_at) == START + timedelta(hours=70)
