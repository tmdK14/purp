"""Plan 7 Phase 3E — the bounded, restart-safe reconciliation worker.

Covers the heartbeat upsert, one bounded cycle, the bounded loop runner
(``max_cycles`` / ``should_stop``), jittered sleeps, error handling, and
restart-safety (a fresh session per cycle via ``session_factory``).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
import app.v1.models  # noqa: F401
import app.trading.models  # noqa: F401

from app.trading.domain.proposal_states import ProposalState
from app.trading.execution import proposal_service as ps
from app.trading.execution.proposal_service import (
    ActorType,
    ProposalDraft,
    advance_to_submitting,
    approve_proposal,
    create_proposal,
)
from app.trading.models.live_agent import LiveAgent
from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat
from app.trading.reconciliation.proposal_contract import ProposalReconciliationResult
from app.trading.reconciliation.worker import (
    WORKER_NAME,
    beat,
    reconciliation_loop,
    run_reconciliation_cycle,
)
from app.venues.lighter.types import MarketMeta

D = Decimal
NOW = datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    return eng


@pytest.fixture()
def session(engine):
    with Session(engine) as s:
        yield s


@pytest.fixture()
def meta() -> MarketMeta:
    return MarketMeta(
        market_id=1, symbol="ETH", status="active", size_decimals=3,
        price_decimals=2, min_base_amount=D("0.001"), min_quote_amount=D("1"),
        taker_fee=D("0.001"), maker_fee=D("0.001"),
    )


class FixedReconciler:
    def __init__(self, state=ProposalState.OPEN):
        self.state = state
        self.calls = 0

    def reconcile(self, request):
        self.calls += 1
        return ProposalReconciliationResult(
            reconciled_state=self.state, fill_quantity=D(0), remaining_quantity=D(0),
            venue_order_status=None, mismatch_reasons=(), freshness_at=NOW,
        )


class RaisingReconciler:
    def reconcile(self, request):
        raise RuntimeError("venue read exploded")


def _agent(session, environment="mainnet") -> LiveAgent:
    la = LiveAgent(agent_id=1, environment=environment, state="DRAFT", venue_account_index=7)
    session.add(la)
    session.commit()
    session.refresh(la)
    return la


def _seed_open(session, agent, meta, *, key="k1"):
    draft = ProposalDraft(
        live_agent_id=agent.id, agent_id=agent.agent_id, strategy_version_id=1,
        environment=agent.environment, market="ETH", market_id=1, side="buy",
        order_type="LIMIT", time_in_force="GOOD_TILL_TIME", reduce_only=False,
        quantity=D("1.5"), price=D("100"), stop_price=None, take_profit_price=None,
        rationale="r", confidence=None, generated_at=NOW,
        expires_at=NOW + timedelta(hours=5), strategy_run_id="run-1",
        market_snapshot_id="snap-1", risk_decision_id=None, approval_mode="MANUAL",
        correlation_id="c",
    )
    p = create_proposal(
        session, draft=draft, meta=meta, idempotency_key=key,
        actor_type=ActorType.USER, actor_id="u1", now=NOW,
    ).proposal
    approve_proposal(
        session, proposal=p, actor_type=ActorType.USER, actor_id="u1",
        idempotency_key=key, now=NOW, risk_decision="ALLOW",
    )
    advance_to_submitting(session, proposal=p, submission_enabled=True, now=NOW)
    ps._apply_transition(
        session, p, ProposalState.OPEN, actor_type=ActorType.SYSTEM, actor_id=None,
        reason_code="test_setup", idempotency_key=None, now=NOW,
    )
    session.commit()
    return p


# --------------------------------------------------------------------------- #
# beat
# --------------------------------------------------------------------------- #
def test_beat_upserts_and_increments_cycles(session):
    r1 = beat(session, environment="mainnet", status="RUNNING")
    assert r1.status == "RUNNING" and r1.cycles == 0
    r2 = beat(session, environment="mainnet", status="IDLE", increment=True)
    assert r2.id == r1.id  # same single row (upsert)
    assert r2.status == "IDLE" and r2.cycles == 1
    r3 = beat(session, environment="mainnet", status="IDLE", increment=True)
    assert r3.cycles == 2
    rows = session.exec(
        select(WorkerHeartbeat).where(WorkerHeartbeat.environment == "mainnet")
    ).all()
    assert len(rows) == 1  # never a second heartbeat row per env


# --------------------------------------------------------------------------- #
# run_reconciliation_cycle
# --------------------------------------------------------------------------- #
def test_cycle_reconciles_agents_and_records_heartbeat(session, meta):
    agent = _agent(session)
    _seed_open(session, agent, meta)
    rec = FixedReconciler(ProposalState.OPEN)
    runs = run_reconciliation_cycle(session, environment="mainnet", reconciler=rec)
    assert len(runs) == 1
    hb = session.exec(
        select(WorkerHeartbeat).where(
            WorkerHeartbeat.worker == WORKER_NAME,
            WorkerHeartbeat.environment == "mainnet",
        )
    ).first()
    assert hb.status == "IDLE"
    assert hb.cycles == 1  # RUNNING (no incr) -> IDLE (incr)
    assert rec.calls == 1


def test_cycle_only_touches_its_environment(session, meta):
    a1 = _agent(session, environment="mainnet")
    a2 = LiveAgent(agent_id=2, environment="testnet", state="DRAFT", venue_account_index=8)
    session.add(a2)
    session.commit()
    runs = run_reconciliation_cycle(
        session, environment="mainnet", reconciler=FixedReconciler()
    )
    assert len(runs) == 1
    assert all(r.environment == "mainnet" for r in runs)


# --------------------------------------------------------------------------- #
# reconciliation_loop
# --------------------------------------------------------------------------- #
def test_loop_runs_exactly_max_cycles_with_jittered_sleeps(engine):
    with Session(engine) as s:
        _agent(s)
    sleeps: list[float] = []
    factory_calls = {"n": 0}

    def factory():
        factory_calls["n"] += 1
        return Session(engine)

    completed = reconciliation_loop(
        factory, environment="mainnet", reconciler=FixedReconciler(),
        interval_seconds=1.0, max_cycles=3, sleep=sleeps.append,
    )
    assert completed == 3
    assert len(sleeps) == 3  # one jittered sleep per cycle
    assert all(s >= 0.0 for s in sleeps)
    assert factory_calls["n"] == 3  # restart-safe: a fresh session per cycle


def test_loop_stops_early_on_should_stop(engine):
    with Session(engine) as s:
        _agent(s)
    sleeps: list[float] = []
    state = {"n": 0}

    def should_stop() -> bool:
        state["n"] += 1
        return state["n"] >= 2  # False at cycle start, True right after first run

    completed = reconciliation_loop(
        lambda: Session(engine), environment="mainnet", reconciler=FixedReconciler(),
        interval_seconds=1.0, max_cycles=10, sleep=sleeps.append, should_stop=should_stop,
    )
    assert completed == 1
    assert sleeps == []  # broke out before sleeping


def test_loop_swallows_cycle_exception_and_marks_error(engine, meta):
    with Session(engine) as s:
        agent = _agent(s)
        _seed_open(s, agent, meta)

    completed = reconciliation_loop(
        lambda: Session(engine), environment="mainnet", reconciler=RaisingReconciler(),
        interval_seconds=0.0, max_cycles=2, sleep=lambda _s: None,
    )
    assert completed == 0  # every cycle failed but the loop did not crash
    with Session(engine) as s:
        hb = s.exec(
            select(WorkerHeartbeat).where(WorkerHeartbeat.environment == "mainnet")
        ).first()
        assert hb is not None and hb.status == "ERROR"


def test_loop_idempotent_runs_create_distinct_records(engine, meta):
    with Session(engine) as s:
        agent = _agent(s)
        _seed_open(s, agent, meta)

    reconciliation_loop(
        lambda: Session(engine), environment="mainnet", reconciler=FixedReconciler(),
        interval_seconds=0.0, max_cycles=2, sleep=lambda _s: None,
    )
    with Session(engine) as s:
        runs = s.exec(select(ReconciliationRun)).all()
        assert len(runs) == 2  # two cycles -> two distinct runs
        assert len({r.recon_run_id for r in runs}) == 2


def test_loop_zero_max_cycles_is_noop(engine):
    completed = reconciliation_loop(
        lambda: Session(engine), environment="mainnet", reconciler=FixedReconciler(),
        interval_seconds=1.0, max_cycles=0, sleep=lambda _s: None,
    )
    assert completed == 0
