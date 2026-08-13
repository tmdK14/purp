"""Restart-safe emergency controller runtime (Plan 3).

Wires the pure decision core (:mod:`app.health_quorum` + :mod:`app.runner`) to
side-effecting ports (:mod:`app.ports`) and drives one safety iteration at a
time. The controller holds no credential and signs nothing itself; it asks the
isolated signer to cancel and submit.

Fail-closed discipline, enforced and tested here:

* The quorum decides *whether* to act. Until it is FAIL_CLOSED the controller
  touches no position at all.
* When fail-closed, the controller ALWAYS cancels every open order first, then
  plans a bounded reduce-only flatten. A cancel failure is recorded and
  tolerated -- it never aborts the safety path.
* ``attempt_number`` is loaded from durable storage so backoff/widening resume
  correctly across process restarts.
* Nothing is submitted while an order is UNKNOWN, while the signer is
  unavailable, or on a stale/unusable book (``reference_price is None``). Every
  submitted plan is independently re-checked to be reduce-only and within the
  emergency slippage ceiling.
* The incident is never marked COMPLETE until the reconciled position is flat.
* No operational exception escapes :meth:`EmergencyController.step` -- a crashed
  safety loop is worse than a retryable failure, so operational errors are
  converted to a typed, fail-closed outcome and the loop lives on.

DELIBERATE PROPAGATION: only the pure planner's ``assert`` on the slippage
ceiling (a programming-error tripwire in :func:`app.runner.plan_next_exit`)
would ever propagate; we do *not* swallow such invariant violations, because a
plan that breaches the ceiling indicates a logic bug that must fail loudly
rather than be retried silently.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from app.health_quorum import HealthQuorum, QuorumState
from app.ports import (
    ExitAttempt,
    ExitState,
    HealthProbePort,
    IncidentStorePort,
    SignerControlPort,
    VenueReadPort,
)
from app.runner import ExitContext, ExitStatus, plan_next_exit

__all__ = ["StepOutcome", "EmergencyController"]

# Status returned when the quorum has not failed closed and no exit is in flight.
_STATUS_NONE = "NONE"


@dataclass(frozen=True, slots=True)
class StepOutcome:
    """The typed result of one :meth:`EmergencyController.step` iteration.

    ``action`` is ``"none"`` (quorum healthy, nothing touched) or ``"flatten"``
    (a fail-closed cancel-then-flatten cycle ran). ``status`` mirrors
    :class:`app.runner.ExitStatus` (or :data:`_STATUS_NONE`). ``submission_ref``
    is the venue reference for a successful reduce-only submit, else ``None``.
    ``cancel_failures`` counts cancels that raised but were tolerated.
    """

    quorum_state: QuorumState
    action: str
    status: str
    attempt_number: int
    retry_delay_ms: int
    reason: str
    submission_ref: str | None
    cancel_failures: int


class EmergencyController:
    """Drives one restart-safe emergency-exit iteration per :meth:`step` call."""

    def __init__(
        self,
        *,
        probe: HealthProbePort,
        venue: VenueReadPort,
        signer: SignerControlPort,
        store: IncidentStorePort,
        quorum: HealthQuorum,
        normal_slippage_bps: Decimal,
        max_emergency_slippage_bps: Decimal,
        size_decimals: int,
        price_decimals: int,
        monitoring_path: str = "monitor",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._probe = probe
        self._venue = venue
        self._signer = signer
        self._store = store
        self._quorum = quorum
        self._normal_slippage_bps = normal_slippage_bps
        self._max_emergency_slippage_bps = max_emergency_slippage_bps
        self._size_decimals = size_decimals
        self._price_decimals = price_decimals
        self._monitoring_path = monitoring_path
        self._clock = clock or time.monotonic

    # ----------------------------------------------------------------- health
    def observe_health(self, now: float) -> QuorumState:
        """Probe every path and feed it into the quorum; return the new state.

        A probe that itself raises is treated as an unhealthy *monitoring* path
        (a single path -> never flattens on its own), never as healthy and never
        as a crash. Critical observations pass through as critical, bypassing the
        grace window immediately.
        """
        try:
            observations = self._probe.probe(now)
        except Exception:
            # The monitoring source itself failed: record it as one unhealthy
            # path. Never interpret a broken probe as "all healthy".
            self._quorum.observe(
                path=self._monitoring_path, healthy=False, now=now, critical=False
            )
            return self._quorum.state

        for path, obs in observations.items():
            self._quorum.observe(
                path=path, healthy=obs.healthy, now=now, critical=obs.critical
            )
        return self._quorum.state

    # ------------------------------------------------------------------- step
    def step(self, agent_id: str, now: float) -> StepOutcome:
        """Run one restart-safe safety iteration for ``agent_id``.

        Returns a typed :class:`StepOutcome`. Operational failures never escape
        (the safety loop must survive); they surface as a fail-closed
        ``EMERGENCY_EXIT_INCOMPLETE``/``BLOCKED`` outcome with a retry delay.
        """
        state = self.observe_health(now)

        if not self._quorum.should_fail_closed():
            # Quorum has not failed closed: touch NO position.
            return StepOutcome(
                quorum_state=state,
                action="none",
                status=_STATUS_NONE,
                attempt_number=0,
                retry_delay_ms=0,
                reason="quorum not fail-closed; no position action",
                submission_ref=None,
                cancel_failures=0,
            )

        # --- FAIL-CLOSED: cancel every open order FIRST (tolerate failures) ---
        cancel_failures = self._cancel_open_orders(agent_id)

        # --- Resume attempt_number from durable storage (restart-safety) ---
        prior = self._store.load_state(agent_id)
        attempt_number = prior.attempt_number if prior is not None else 0

        # --- Read authoritative venue state (fail closed on any read error) ---
        try:
            position = self._venue.reconciled_position(agent_id)
            ref_price = self._venue.reference_price(agent_id)
            venue_book_fresh = self._venue.book_is_fresh(agent_id)
            unknown_outstanding = self._venue.unknown_order_outstanding(agent_id)
        except Exception:
            reason = "authoritative venue read failed; cannot flatten safely, will retry"
            self._store.save_state(
                agent_id, ExitState(ExitStatus.INCOMPLETE, attempt_number, reason)
            )
            return StepOutcome(
                quorum_state=state,
                action="flatten",
                status=ExitStatus.INCOMPLETE,
                attempt_number=attempt_number,
                retry_delay_ms=_read_failure_backoff(attempt_number),
                reason=reason,
                submission_ref=None,
                cancel_failures=cancel_failures,
            )

        # A missing reference price is a stale/unusable book -> BLOCKED. Never a
        # guessed price; the placeholder below is never reached by the planner
        # because book_is_fresh short-circuits to BLOCKED first.
        book_is_fresh = venue_book_fresh and ref_price is not None

        ctx = ExitContext(
            reconciled_position=position,
            normal_slippage_bps=self._normal_slippage_bps,
            max_emergency_slippage_bps=self._max_emergency_slippage_bps,
            attempt_number=attempt_number,
            reference_price=ref_price if ref_price is not None else Decimal(0),
            size_decimals=self._size_decimals,
            price_decimals=self._price_decimals,
            book_is_fresh=book_is_fresh,
            signer_available=self._signer.is_available(),
            unknown_order_outstanding=unknown_outstanding,
        )

        result = plan_next_exit(ctx)

        if result.status == ExitStatus.COMPLETE:
            # Position confirmed flat: only now is the incident cleared.
            self._store.save_state(
                agent_id, ExitState(ExitStatus.COMPLETE, attempt_number, result.reason)
            )
            return StepOutcome(
                quorum_state=state,
                action="flatten",
                status=ExitStatus.COMPLETE,
                attempt_number=attempt_number,
                retry_delay_ms=0,
                reason=result.reason,
                submission_ref=None,
                cancel_failures=cancel_failures,
            )

        if result.status == ExitStatus.BLOCKED:
            # Cannot act safely (unknown order / no signer / stale book).
            # Submit NOTHING; keep the incident open and schedule a retry.
            self._store.save_state(
                agent_id, ExitState(ExitStatus.INCOMPLETE, attempt_number, result.reason)
            )
            return StepOutcome(
                quorum_state=state,
                action="flatten",
                status=ExitStatus.BLOCKED,
                attempt_number=attempt_number,
                retry_delay_ms=result.retry_delay_ms,
                reason=result.reason,
                submission_ref=None,
                cancel_failures=cancel_failures,
            )

        # --- INCOMPLETE: a bounded reduce-only plan is ready to submit ---
        plan = result.plan
        assert plan is not None  # runner guarantees a plan on INCOMPLETE

        # Independent re-enforcement of the two hardest invariants before we send
        # anything to the signer: reduce-only AND within the emergency ceiling.
        if not plan.reduce_only or plan.slippage_bps > self._max_emergency_slippage_bps:
            reason = "planned exit failed reduce-only / slippage-ceiling recheck; refusing to submit"
            self._store.save_state(
                agent_id, ExitState(ExitStatus.INCOMPLETE, attempt_number, reason)
            )
            return StepOutcome(
                quorum_state=state,
                action="flatten",
                status=ExitStatus.BLOCKED,
                attempt_number=attempt_number,
                retry_delay_ms=result.retry_delay_ms,
                reason=reason,
                submission_ref=None,
                cancel_failures=cancel_failures,
            )

        try:
            submission_ref = self._signer.submit_reduce_only(agent_id, plan)
        except Exception:
            # A failed submit must NEVER lose the incident and NEVER look COMPLETE.
            reason = "reduce-only submit failed; incident remains EMERGENCY_EXIT_INCOMPLETE"
            self._store.save_state(
                agent_id, ExitState(ExitStatus.INCOMPLETE, attempt_number, reason)
            )
            return StepOutcome(
                quorum_state=state,
                action="flatten",
                status=ExitStatus.INCOMPLETE,
                attempt_number=attempt_number,
                retry_delay_ms=result.retry_delay_ms,
                reason=reason,
                submission_ref=None,
                cancel_failures=cancel_failures,
            )

        next_attempt = attempt_number + 1
        self._store.record_attempt(
            agent_id,
            ExitAttempt(
                kind="submit",
                attempt_number=attempt_number,
                reason=result.reason,
                submission_ref=submission_ref,
            ),
        )
        self._store.save_state(
            agent_id, ExitState(ExitStatus.INCOMPLETE, next_attempt, result.reason)
        )
        return StepOutcome(
            quorum_state=state,
            action="flatten",
            status=ExitStatus.INCOMPLETE,
            attempt_number=next_attempt,
            retry_delay_ms=result.retry_delay_ms,
            reason=result.reason,
            submission_ref=submission_ref,
            cancel_failures=cancel_failures,
        )

    # --------------------------------------------------------------- internals
    def _cancel_open_orders(self, agent_id: str) -> int:
        """Cancel every open order. Tolerate failures; return the failure count.

        A cancel that raises is recorded and counted but never aborts the safety
        cycle -- flattening must proceed regardless.
        """
        try:
            order_ids = list(self._venue.open_order_ids(agent_id))
        except Exception:
            # Cannot even list open orders: record one tolerated failure and
            # proceed to flatten planning (do not abort the safety path).
            self._store.record_attempt(
                agent_id,
                ExitAttempt(
                    kind="cancel_failed",
                    attempt_number=-1,
                    reason="open-order listing failed; proceeding to flatten",
                ),
            )
            return 1

        failures = 0
        for venue_order_id in order_ids:
            try:
                self._signer.cancel_order(agent_id, venue_order_id)
            except Exception:
                failures += 1
                self._store.record_attempt(
                    agent_id,
                    ExitAttempt(
                        kind="cancel_failed",
                        attempt_number=-1,
                        reason="cancel failed; tolerated, continuing flatten",
                    ),
                )
        return failures


_BASE_RETRY_MS = 500
_MAX_RETRY_MS = 30000


def _read_failure_backoff(attempt: int) -> int:
    """Bounded exponential backoff for venue-read failures (mirrors the runner)."""
    return min(_MAX_RETRY_MS, _BASE_RETRY_MS * (2 ** min(max(attempt, 0), 6)))
