"""Restart-safe scheduling driver for the emergency controller (Plan 3).

This is the thin, testable loop that repeatedly asks the
:class:`~app.controller.EmergencyController` to run one safety iteration per
agent. All the hard fail-closed reasoning lives in the controller and the pure
decision core; this module only schedules and, above all, *stays alive*.

Guarantees:

* **Per-agent isolation.** :func:`run_once` steps every agent even if one
  agent's step raises -- one agent's failure must never starve the others of a
  safety cycle. A raising agent is logged (sanitized) and skipped; it is stepped
  again on the next pass.
* **Never exits on operational error.** :func:`run_forever` converts any
  unexpected error into a logged, sanitized event and continues. A crashed
  safety loop is strictly worse than a retryable failure, so only an explicit
  ``stop`` predicate (wired to shutdown signals by the entrypoint) ends it.
* **Monotonic time.** The quorum requires monotonic, non-decreasing observation
  times (see :meth:`app.health_quorum.HealthQuorum.observe`). The ``clock`` is
  therefore injectable and defaults to :func:`time.monotonic`; callers must not
  pass a wall clock that can jump backwards.
* **No signal wiring here.** Signal handling is the entrypoint's job so this
  module stays trivially unit-testable with injected ``clock``/``sleep``/``stop``.

Nothing sensitive is ever logged: only agent ids, statuses, and sanitized
reasons already present on :class:`~app.controller.StepOutcome`.
"""
from __future__ import annotations

import logging
import time
from typing import Callable, Sequence

from app.controller import EmergencyController, StepOutcome

__all__ = ["run_once", "run_forever"]

_LOG = logging.getLogger("emergency_controller.loop")

# Floor for the inter-cycle sleep. Even when an outcome asks for a shorter (or
# zero) retry delay, we never spin faster than this, so the loop cannot become a
# busy-loop against the venue/signer.
_DEFAULT_MIN_INTERVAL_MS = 500


def run_once(
    controller: EmergencyController,
    agent_ids: Sequence[str],
    now: float,
) -> list[StepOutcome]:
    """Step every agent once at observation time ``now``.

    Returns the :class:`StepOutcome` for each agent that completed a step. A
    per-agent failure is caught, logged (sanitized), and skipped so the remaining
    agents still get their safety cycle; the skipped agent is retried next pass.
    ``controller.step`` is designed never to raise on operational errors, so an
    exception here indicates an unexpected fault -- we still refuse to let it
    abort the sweep.
    """
    outcomes: list[StepOutcome] = []
    for agent_id in agent_ids:
        try:
            outcomes.append(controller.step(agent_id, now))
        except Exception:  # noqa: BLE001 -- one agent must never starve the rest.
            _LOG.exception(
                "emergency step raised for agent %s; continuing with other agents",
                agent_id,
            )
    return outcomes


def _next_delay_ms(outcomes: Sequence[StepOutcome], min_interval_ms: int) -> int:
    """Sleep by the SHORTEST positive retry delay, floored at ``min_interval_ms``.

    A shorter requested delay means an agent wants a prompt retry, so we honor the
    most urgent request across all agents -- but never dip below the floor.
    """
    positives = [o.retry_delay_ms for o in outcomes if o.retry_delay_ms > 0]
    base = min(positives) if positives else min_interval_ms
    return max(min_interval_ms, base)


def run_forever(
    controller: EmergencyController,
    agent_ids: Sequence[str],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    stop: Callable[[], bool] | None = None,
    min_interval_ms: int = _DEFAULT_MIN_INTERVAL_MS,
) -> None:
    """Drive :func:`run_once` until ``stop`` requests graceful shutdown.

    ``clock`` MUST be monotonic non-decreasing (default :func:`time.monotonic`);
    it is read once per cycle and fed to the controller as the observation time.
    ``sleep`` receives seconds. ``stop`` (if given) is polled at the top of each
    cycle -- when it returns truthy the loop returns cleanly. The loop NEVER
    returns for any other reason: every operational error is logged (sanitized)
    and the loop continues.
    """
    while True:
        if stop is not None and stop():
            return
        try:
            now = clock()
            outcomes = run_once(controller, agent_ids, now)
            delay_ms = _next_delay_ms(outcomes, min_interval_ms)
        except Exception:  # noqa: BLE001 -- the safety loop must never crash out.
            _LOG.exception("emergency loop cycle failed; continuing")
            delay_ms = min_interval_ms
        if stop is not None and stop():
            return
        sleep(delay_ms / 1000.0)
