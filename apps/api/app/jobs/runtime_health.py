"""Duplicate-safe database monitor for runtime heartbeat health."""
from __future__ import annotations

import asyncio
import time
from datetime import timedelta

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from ..config import settings
from ..database import engine
from ..models import AgentDeployment
from ..v1.heartbeat import (
    _append_transition_event,
    _transition_statement,
    database_now,
)
from ..v1.observability.logging import get_logger, log_event
from ..v1.observability.metrics import (
    JOB_DURATION_SECONDS,
    JOB_LAST_SUCCESS_TIMESTAMP,
    JOB_RUNS_TOTAL,
    RUNTIME_HEARTBEAT_STALE_AGENTS,
)
from ..v1.risk.state import on_runtime_disconnected

_log = get_logger(__name__)


def transition_stale_deployments_once(session: Session, limit: int = 100) -> int:
    """Perform at most one declared health edge per stale deployment."""
    now = database_now(session)
    degraded_cutoff = now - timedelta(seconds=settings.runtime_degraded_seconds)
    disconnected_cutoff = now - timedelta(
        seconds=settings.runtime_disconnected_seconds
    )
    query = (
        select(AgentDeployment)
        .where(
            or_(
                and_(
                    AgentDeployment.status == "running",
                    AgentDeployment.last_heartbeat_at <= degraded_cutoff,
                ),
                and_(
                    AgentDeployment.status == "degraded",
                    AgentDeployment.last_heartbeat_at <= disconnected_cutoff,
                ),
            )
        )
        .order_by(AgentDeployment.last_heartbeat_at.asc(), AgentDeployment.id.asc())
        .limit(limit)
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)
    candidates = list(session.exec(query).all())
    # Current count of agents observed stale by this pass. Set before the
    # transition loop runs (rather than after) so the gauge reflects what this
    # scan actually found, whether or not every candidate's edge commits.
    RUNTIME_HEARTBEAT_STALE_AGENTS.set(len(candidates))
    changed = 0
    try:
        for deployment in candidates:
            expected = deployment.status
            target = "degraded" if expected == "running" else "disconnected"
            row = session.exec(
                _transition_statement(
                    deployment_id=deployment.id,
                    expected_status=expected,
                    expected_version=deployment.state_version,
                    target_status=target,
                    now=now,
                ).execution_options(synchronize_session=False)
            ).first()
            if row is None:
                continue
            mapping = row._mapping
            _append_transition_event(
                session,
                agent_id=mapping["agent_id"],
                deployment_id=mapping["id"],
                expected_status=expected,
                target_status=target,
                state_version=mapping["state_version"],
                now=now,
                credential_id=None,
            )
            # The guarded transition above fires at most once per real edge, so
            # wiring the disconnect handler here -- and only when the edge that
            # actually took is degraded->disconnected -- calls it exactly once
            # per transition rather than once per scan. Cancelling the vault's
            # working orders and locking it close-only is the risk-state
            # consequence of the runtime going dark.
            if target == "disconnected":
                on_runtime_disconnected(session, deployment)
            changed += 1
        session.commit()
        return changed
    except Exception:
        session.rollback()
        raise


def _run_health_pass() -> int:
    with Session(engine) as session:
        return transition_stale_deployments_once(session)


async def runtime_health_loop() -> None:
    """Run one bounded pass per tick, using a fresh session each time."""
    while True:
        job_started = time.perf_counter()
        try:
            await asyncio.to_thread(_run_health_pass)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the next bounded pass retries
            JOB_RUNS_TOTAL.labels(job="runtime_health", result="failure").inc()
            log_event(
                _log, "ERROR", "job.runtime_health.loop_warning", str(error),
                job="runtime_health", result="failure", error_code=type(error).__name__,
            )
        else:
            JOB_RUNS_TOTAL.labels(job="runtime_health", result="success").inc()
            JOB_LAST_SUCCESS_TIMESTAMP.labels(job="runtime_health").set(time.time())
        finally:
            JOB_DURATION_SECONDS.labels(job="runtime_health").observe(
                time.perf_counter() - job_started
            )
        await asyncio.sleep(settings.runtime_monitor_seconds)
