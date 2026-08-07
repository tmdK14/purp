"""Bounded, read-only reconciliation worker (Plan 7, Phase 3E).

A restart-safe, emergency-stop-compatible periodic worker: each cycle reconciles
every live agent in the environment (read-only), updates an explicit heartbeat,
and is bounded (finite per-cycle work, bounded retries, jitter, no infinite
polling in a single call). It never writes to a venue and never retries a submit.
The loop runner takes an explicit ``max_cycles`` / stop predicate so it is fully
testable and never runs unbounded.
"""
from __future__ import annotations

import random
from datetime import datetime, timezone
from typing import Callable, Optional

from sqlmodel import Session, select

from app.trading.models.live_agent import LiveAgent
from app.trading.models.reconciliation import ReconciliationRun, WorkerHeartbeat
from app.trading.reconciliation.proposal_contract import ProposalReconciler
from app.trading.reconciliation.proposal_recon_service import reconcile_agent

__all__ = ["beat", "run_reconciliation_cycle", "reconciliation_loop", "WORKER_NAME"]

WORKER_NAME = "reconciliation"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def beat(
    session: Session,
    *,
    environment: str,
    status: str,
    worker: str = WORKER_NAME,
    now: Optional[datetime] = None,
    increment: bool = False,
) -> WorkerHeartbeat:
    """Upsert the worker's heartbeat row (mutable, single row per env)."""
    ts = now or _now()
    row = session.exec(
        select(WorkerHeartbeat).where(
            WorkerHeartbeat.worker == worker,
            WorkerHeartbeat.environment == environment,
        )
    ).first()
    if row is None:
        row = WorkerHeartbeat(
            worker=worker, environment=environment, status=status,
            last_beat_at=ts, cycles=1 if increment else 0, created_at=ts, updated_at=ts,
        )
    else:
        row.status = status
        row.last_beat_at = ts
        if increment:
            row.cycles = int(row.cycles) + 1
        row.updated_at = ts
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def run_reconciliation_cycle(
    session: Session,
    *,
    environment: str,
    reconciler: ProposalReconciler,
    now: Optional[datetime] = None,
    freshness_budget_s: int = 300,
    max_agents: int = 500,
) -> list[ReconciliationRun]:
    """One bounded cycle: reconcile every agent in ``environment`` (read-only).

    Records a heartbeat before and after. Read-only reconciliation is permitted
    even under emergency stop, so this cycle is emergency-stop-compatible.
    """
    ts = now or _now()
    beat(session, environment=environment, status="RUNNING", now=ts)
    agents = session.exec(
        select(LiveAgent).where(LiveAgent.environment == environment).limit(max_agents)
    ).all()
    runs: list[ReconciliationRun] = []
    for agent in agents:
        run = reconcile_agent(
            session, live_agent=agent, reconciler=reconciler,
            now=ts, freshness_budget_s=freshness_budget_s,
        )
        runs.append(run)
    beat(session, environment=environment, status="IDLE", now=_now(), increment=True)
    return runs


def reconciliation_loop(
    session_factory: Callable[[], Session],
    *,
    environment: str,
    reconciler: ProposalReconciler,
    interval_seconds: float,
    max_cycles: int,
    sleep: Callable[[float], None],
    should_stop: Optional[Callable[[], bool]] = None,
    jitter_ratio: float = 0.1,
    freshness_budget_s: int = 300,
) -> int:
    """Run at most ``max_cycles`` bounded cycles. Returns the number completed.

    Never infinite: ``max_cycles`` bounds it and ``should_stop`` can end it
    early. Uses a fresh session per cycle (restart-safe) and jittered sleeps.
    An exception in one cycle is swallowed after a heartbeat so the loop is
    resilient, but retries are bounded by ``max_cycles`` (no tight retry).
    """
    completed = 0
    for _ in range(max(0, max_cycles)):
        if should_stop is not None and should_stop():
            break
        session = session_factory()
        try:
            run_reconciliation_cycle(
                session, environment=environment, reconciler=reconciler,
                freshness_budget_s=freshness_budget_s,
            )
            completed += 1
        except Exception:
            try:
                beat(session, environment=environment, status="ERROR")
            except Exception:
                pass
        finally:
            session.close()
        if should_stop is not None and should_stop():
            break
        jitter = 1.0 + random.uniform(-jitter_ratio, jitter_ratio)
        sleep(max(0.0, interval_seconds * jitter))
    return completed
