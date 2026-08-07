"""The agent worker: finds due deployments and evaluates them.

Every cycle runs in a worker thread, never on the event loop. That rule is not
theoretical here — the collector already froze this server for 10-20s at a time
by rebuilding a read model inline, and an agent cycle does strictly more work
(bar construction, indicator maths, several writes per market).

`claim_due` is the concurrency control. A deployment is claimed by advancing its
`next_run_at` inside the same transaction that reads it, so a second worker — or
a restart mid-cycle — sees a deployment that is no longer due rather than
evaluating the same slot twice and doubling the agent's positions.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from ..config import settings
from ..database import engine
from ..models import AgentDeployment
from ..services.agent_runtime import run_once
from ..v1.observability.logging import get_logger, log_event
from ..v1.observability.metrics import (
    JOB_DURATION_SECONDS,
    JOB_LAST_SUCCESS_TIMESTAMP,
    JOB_RUNS_TOTAL,
)

_log = get_logger(__name__)


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def claim_due(session: Session, now: datetime, limit: int) -> list[int]:
    """Claim deployments whose next run is due, and return their ids.

    The claim is the `next_run_at` advance: committing it before any evaluation
    means a crash mid-cycle costs one skipped slot rather than a duplicated one.
    Losing a cycle is recoverable; trading it twice is not.

    **Atomicity across replicas.** A plain read-then-write is only safe while
    exactly one worker exists: two API replicas would both read the same due row,
    both advance it, and both evaluate — opening the position twice. On
    PostgreSQL the select takes `FOR UPDATE SKIP LOCKED`, so a row being claimed
    elsewhere is passed over rather than waited on or duplicated.

    SQLite has no such clause and no meaningful concurrency here (one process,
    one writer), so it keeps the plain path. The dialect check is deliberate
    rather than a blanket `try`: silently degrading to a racy claim on a database
    that *does* support locking is the failure this exists to prevent.
    """
    query = (
        select(AgentDeployment)
        .where(
            AgentDeployment.status == "running",
            AgentDeployment.next_run_at != None,  # noqa: E711
            AgentDeployment.next_run_at <= now,
        )
        .order_by(AgentDeployment.next_run_at.asc())
        .limit(limit)
    )
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)

    due = session.exec(query).all()
    claimed: list[int] = []
    for deployment in due:
        deployment.next_run_at = now + timedelta(seconds=deployment.evaluation_interval_seconds)
        session.add(deployment)
        claimed.append(deployment.id)
    session.commit()
    return claimed


def run_due_deployments_once(limit: int = 25) -> dict:
    """One worker pass. Blocking by design — call it from a thread."""
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        claimed = claim_due(session, now, limit)

    evaluated, skipped, failed, errors = 0, 0, 0, []
    for deployment_id in claimed:
        # A fresh session per deployment so one agent's failure cannot roll back
        # another's decisions.
        with Session(engine) as session:
            deployment = session.get(AgentDeployment, deployment_id)
            if deployment is None or deployment.status != "running":
                continue
            try:
                run = run_once(session, deployment, trigger="scheduled", now=now)
                session.commit()
                if run.status == "complete":
                    evaluated += 1
                elif run.status == "skipped":
                    skipped += 1
                else:
                    failed += 1
                    errors.append(f"deployment {deployment_id}: {run.error}")
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                failed += 1
                errors.append(f"deployment {deployment_id}: {type(exc).__name__}: {exc}")

    return {
        "claimed": len(claimed), "evaluated": evaluated, "skipped": skipped,
        "failed": failed, "errors": errors[:10],
    }


async def agent_worker_loop() -> None:
    """Poll for due deployments forever, off the event loop.

    Records `purp_job_runs_total{job="agent_worker"}` (and its duration/
    last-success companions) for THIS process's executions only. This loop is
    also reused verbatim by the separate `start_worker.py` process; that
    process's executions are not covered by this API's `/metrics` (see
    `main.py::_JOB_CATALOG`'s docstring).

    Every cycle first refreshes the Redis worker heartbeat that
    `/health/worker` reads. Writing it at the *top* of the loop (off the event
    loop, like the pass itself) means a wedged or crash-looping cycle stops
    refreshing it, so the heartbeat goes stale and the readiness gate fails
    closed — exactly the liveness signal API HTTP health cannot give.
    """
    from ..ops.worker_heartbeat import write_heartbeat

    # Carried across cycles so the heartbeat reports the *last* observed outcome;
    # `degraded_reason` is a sanitized exception class name, never a message.
    last_success_ts: float | None = None
    last_error_ts: float | None = None
    degraded_reason: str | None = None
    while True:
        try:
            await asyncio.to_thread(
                write_heartbeat,
                loops={"agent_loop": True, "source_refresh": True},
                last_success_ts=last_success_ts,
                last_error_ts=last_error_ts,
                degraded_reason=degraded_reason,
            )
        except Exception:  # noqa: BLE001 - a heartbeat write must never kill the loop
            pass

        job_started = time.perf_counter()
        job_result = "failure"
        try:
            result = await asyncio.to_thread(run_due_deployments_once)
            if result["claimed"]:
                log_event(
                    _log, "INFO", "job.agents.completed", "agent worker pass completed",
                    job="agent_worker", result="success",
                    claimed=result["claimed"], evaluated=result["evaluated"],
                    skipped=result["skipped"], failed=result["failed"],
                    # `redact_bounded_details` (via `log_event`) redacts and bounds
                    # this list; it may otherwise carry per-deployment error text.
                    errors=result["errors"],
                )
            job_result = "success"
            last_success_ts = time.time()
            degraded_reason = None
        except Exception as exc:  # noqa: BLE001
            # A broken pass must not kill the loop; the next tick retries.
            last_error_ts = time.time()
            # Class name only — the heartbeat is surfaced on an unauthenticated
            # endpoint, so never carry the exception message.
            degraded_reason = type(exc).__name__
            log_event(
                _log, "ERROR", "job.agents.loop_warning", str(exc),
                job="agent_worker", result="failure", error_code=type(exc).__name__,
            )
        finally:
            JOB_RUNS_TOTAL.labels(job="agent_worker", result=job_result).inc()
            JOB_DURATION_SECONDS.labels(job="agent_worker").observe(
                time.perf_counter() - job_started
            )
            if job_result == "success":
                JOB_LAST_SUCCESS_TIMESTAMP.labels(job="agent_worker").set(time.time())
        await asyncio.sleep(settings.agent_worker_interval_seconds)
