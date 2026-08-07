"""Plan 7 Phase 4 — aggregate platform-risk state (read-only).

Exercises :func:`app.ops.platform_risk.build_platform_risk`: an empty database
reports zeros with no thresholds configured, and seeded agents / proposals /
reconciliation runs / worker heartbeats produce the correct counts. Modeled
gross exposure is the exact decimal sum of open/partially-filled proposal
notionals.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
import app.trading.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.ops.platform_risk import build_platform_risk
from app.trading.models.live_agent import LiveAgent
from app.trading.models.proposals import TradeProposal
from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _agent(session: Session, *, agent_id: int, state: str, env: str = "mainnet") -> int:
    a = LiveAgent(agent_id=agent_id, environment=env, state=state)
    session.add(a)
    session.commit()
    session.refresh(a)
    return a.id


_SEQ = {"n": 0}


def _proposal(
    session: Session,
    *,
    live_agent_id: int,
    state: str,
    quantity: Decimal | None = None,
    price: Decimal | None = None,
    env: str = "mainnet",
) -> TradeProposal:
    _SEQ["n"] += 1
    n = _SEQ["n"]
    p = TradeProposal(
        proposal_id=f"pid-{n}",
        live_agent_id=live_agent_id,
        agent_id=live_agent_id,
        strategy_version_id=1,
        environment=env,
        market="ETH-USD",
        market_id=1,
        side="buy",
        order_type="LIMIT",
        time_in_force="GOOD_TILL_TIME",
        quantity=quantity if quantity is not None else Decimal("1"),
        price=price,
        client_order_id=f"coid-{n}",
        idempotency_key=f"idem-{n}",
        state=state,
        expires_at=NOW + timedelta(hours=1),
    )
    session.add(p)
    session.commit()
    session.refresh(p)
    return p


def test_empty_db_reports_zeros_and_no_thresholds():
    engine = _engine()
    with Session(engine) as session:
        p = build_platform_risk(session)
    assert p.active_agents == 0
    assert p.halted_agents == 0
    assert p.unknown_orders == 0
    assert p.unreconciled_orders == 0
    assert p.stale_reconciliations == 0
    assert p.stale_workers == 0
    assert Decimal(p.modeled_gross_exposure) == Decimal(0)
    assert p.thresholds_configured is False
    assert p.stale_market_data == "UNKNOWN"
    assert isinstance(p.notes, tuple) and p.notes


def test_seeded_counts_are_correct():
    engine = _engine()
    with Session(engine) as session:
        a_active = _agent(session, agent_id=1, state="ACTIVE")
        _agent(session, agent_id=2, state="ACTIVE")
        _agent(session, agent_id=3, state="HALTED")

        _proposal(session, live_agent_id=a_active, state="UNKNOWN")
        _proposal(session, live_agent_id=a_active, state="RECONCILING")

        session.add(
            ReconciliationRun(
                recon_run_id="r-1", scope="AGENT", live_agent_id=a_active,
                environment="mainnet", health="STALE",
            )
        )
        session.add(
            WorkerHeartbeat(worker="reconciler", environment="mainnet", status="ERROR")
        )
        session.commit()

        p = build_platform_risk(session)

    assert p.active_agents == 2
    assert p.halted_agents == 1
    assert p.unknown_orders == 1
    assert p.unreconciled_orders == 1
    assert p.stale_reconciliations == 1
    assert p.stale_workers == 1


def test_modeled_gross_exposure_sums_open_and_partial_notionals():
    engine = _engine()
    with Session(engine) as session:
        a = _agent(session, agent_id=1, state="ACTIVE")
        # Counted: OPEN (2*3=6) + PARTIALLY_FILLED (1*5=5) = 11.
        _proposal(session, live_agent_id=a, state="OPEN",
                  quantity=Decimal("2"), price=Decimal("3"))
        _proposal(session, live_agent_id=a, state="PARTIALLY_FILLED",
                  quantity=Decimal("1"), price=Decimal("5"))
        # Not counted: a PROPOSED order and an OPEN order without a price.
        _proposal(session, live_agent_id=a, state="PROPOSED",
                  quantity=Decimal("9"), price=Decimal("9"))
        _proposal(session, live_agent_id=a, state="OPEN",
                  quantity=Decimal("7"), price=None)

        p = build_platform_risk(session)

    assert Decimal(p.modeled_gross_exposure) == Decimal("11")
    # venue/account exposure mirror the modeled figure in this non-submitting phase.
    assert Decimal(p.venue_exposure) == Decimal("11")
    assert Decimal(p.account_exposure) == Decimal("11")


def test_environment_filter_scopes_counts():
    engine = _engine()
    with Session(engine) as session:
        _agent(session, agent_id=1, state="ACTIVE", env="mainnet")
        _agent(session, agent_id=2, state="ACTIVE", env="testnet")

        mainnet = build_platform_risk(session, environment="mainnet")
        testnet = build_platform_risk(session, environment="testnet")

    assert mainnet.active_agents == 1
    assert testnet.active_agents == 1
    assert mainnet.environment == "mainnet"
