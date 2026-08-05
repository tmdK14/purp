"""Agent worker launcher — no HTTP server, no port.

Runs the loops that must keep going independently of request traffic:

  * the agent worker, which claims due deployments and evaluates them;
  * position reconciliation, which keeps each venue account's comparison fresh
    so `agent_live` is deciding against a checked picture rather than a stale one;
  * source refresh, so an attached link does not stay a permanent snapshot of
    the moment it was added.

Run this as its own service and set `PURP_AGENT_WORKER_ENABLED=false` on the API,
so the loops execute here and only here. Two processes both claiming deployments
is safe on PostgreSQL (the claim takes FOR UPDATE SKIP LOCKED) but pointless, and
on SQLite it is neither.

Migrations are deliberately not run here. The API owns schema at boot; a worker
racing it to migrate is how two processes end up half-applying the same revision.
"""
from __future__ import annotations

import asyncio
import signal
import time

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.database import engine
from app.v1.observability.logging import configure_logging, get_logger, log_event

_log = get_logger("app.worker")


def wait_for_database(max_attempts: int = 24, delay: float = 2.5) -> None:
    """Block until the database answers, without migrating it.

    Deliberately not `init_db`: that runs migrations, and the API already does
    at boot. Two processes racing to migrate is how a revision ends up
    half-applied, which is exactly the state the migration doctor exists to
    recover from — better not to create it.
    """
    for attempt in range(1, max_attempts + 1):
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except OperationalError as exc:
            log_event(
                _log, "WARNING", "worker.database.not_ready",
                "database not ready; retrying",
                attempt=attempt, max_attempts=max_attempts,
                error_code=type(exc).__name__, retry_delay_seconds=delay,
            )
            time.sleep(delay)
    raise RuntimeError("database did not become reachable")


async def _run() -> None:
    # Imported after settings are read so the log lines below reflect the real
    # configuration rather than import-time defaults.
    from app.jobs.agent_worker import agent_worker_loop
    from app.main import _source_refresh_loop

    tasks: list[asyncio.Task] = []

    if settings.launchpad_enabled and settings.agent_worker_interval_seconds > 0:
        log_event(
            _log, "INFO", "worker.startup.agent_loop_enabled",
            "agent loop enabled",
            interval_seconds=settings.agent_worker_interval_seconds,
        )
        tasks.append(asyncio.create_task(agent_worker_loop()))
    else:
        log_event(
            _log, "INFO", "worker.startup.agent_loop_disabled",
            "agent loop disabled by configuration",
        )

    # Live-trading Plan 2: the System B position-reconciliation loop was retired
    # with services/reconciliation.py. Authoritative reconciliation moves to the
    # new Lighter reconciler (app/trading/reconciliation), wired by Plan 3; the
    # worker no longer starts a venue-comparison loop.

    if (
        settings.launchpad_enabled
        and settings.agent_source_refresh_enabled
        and settings.agent_source_refresh_interval_seconds > 0
    ):
        log_event(
            _log, "INFO", "worker.startup.source_refresh_enabled",
            "source refresh loop enabled",
            interval_seconds=settings.agent_source_refresh_interval_seconds,
        )
        tasks.append(asyncio.create_task(_source_refresh_loop()))

    if not tasks:
        log_event(
            _log, "WARNING", "worker.startup.nothing_to_run",
            "nothing to run; exiting rather than idling forever",
        )
        return

    # Startup heartbeat so `/health/worker` sees a fresh signal immediately,
    # rather than reporting the worker missing for the ~60s until the first agent
    # cycle writes one. `loops` reflects which loops this process actually wired.
    from app.ops.worker_heartbeat import write_heartbeat

    write_heartbeat(
        loops={
            "agent_loop": bool(
                settings.launchpad_enabled and settings.agent_worker_interval_seconds > 0
            ),
            "source_refresh": bool(
                settings.launchpad_enabled
                and settings.agent_source_refresh_enabled
                and settings.agent_source_refresh_interval_seconds > 0
            ),
        }
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows does not support add_signal_handler; KeyboardInterrupt
            # still terminates the process there.
            pass

    await stop.wait()
    log_event(_log, "INFO", "worker.shutdown", "shutting down")
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    configure_logging(service="purp-worker", environment=settings.environment)
    # Wait for the database — but do not migrate it. Starting the worker and the
    # API together must not have them racing to apply the same revision.
    wait_for_database()
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass
