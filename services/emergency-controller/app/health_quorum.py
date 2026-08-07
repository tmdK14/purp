"""45-second fail-closed health quorum (Plan 3 §12).

An explicit state machine, not a bag of booleans. It establishes *sustained*
platform failure before triggering a fail-closed flatten, using:

- **two genuinely independent failed paths** — paths are grouped by provider,
  and failures within one group (e.g. a venue REST feed and its order book,
  both from the same endpoint) count once, so a single provider outage cannot
  masquerade as two independent failures;
- **continuous 45-second failure** on a **monotonic** clock — any return of a
  required path resets the timer (a new failure starts a fresh window, never
  resumes the old one);
- a **critical-trigger bypass** (integrity/credential incidents fail closed
  immediately);
- the principle that a monitoring/health-source outage is a single path and, on
  its own, never flattens.

This module is the pure decision core. Persistence of observations across
processes and idempotent incident creation wrap it in the controller runner.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Mapping


class QuorumState(StrEnum):
    HEALTHY = "HEALTHY"
    SUSPECTED_FAILURE = "SUSPECTED_FAILURE"
    GRACE_ACTIVE = "GRACE_ACTIVE"
    FAIL_CLOSED = "FAIL_CLOSED"
    RECOVERING = "RECOVERING"


class HealthQuorum:
    def __init__(
        self,
        *,
        grace_seconds: float = 45.0,
        path_groups: Mapping[str, str],
        min_independent_failures: int = 2,
    ) -> None:
        self._grace = grace_seconds
        self._groups = dict(path_groups)
        self._min = min_independent_failures
        self._failed: dict[str, bool] = {p: False for p in path_groups}
        self._last_time: float | None = None
        self._grace_started_at: float | None = None
        self._state = QuorumState.HEALTHY
        self._critical = False

    @property
    def state(self) -> QuorumState:
        return self._state

    def _independent_failed_count(self) -> int:
        groups = {self._groups[p] for p, failed in self._failed.items() if failed}
        return len(groups)

    def _advance_time(self, now: float) -> None:
        if self._last_time is not None and now < self._last_time:
            raise ValueError("observation time must be monotonic non-decreasing")
        self._last_time = now

    def critical(self, reason: str, now: float) -> QuorumState:
        """A critical integrity/credential incident: fail closed immediately."""
        self._advance_time(now)
        self._critical = True
        self._state = QuorumState.FAIL_CLOSED
        return self._state

    def observe(
        self, *, path: str, healthy: bool, now: float, critical: bool = False
    ) -> QuorumState:
        if path not in self._groups:
            raise KeyError(f"unknown health path {path!r}")
        self._advance_time(now)
        if critical:
            return self.critical(f"critical observation on {path}", now)
        self._failed[path] = not healthy
        independent = self._independent_failed_count()

        if self._critical:
            # Only a full return to health clears a critical fail-closed.
            if independent == 0:
                self._critical = False
                self._state = QuorumState.HEALTHY
            return self._state

        if independent == 0:
            self._grace_started_at = None
            self._state = QuorumState.HEALTHY
            return self._state

        if independent < self._min:
            # One independent failure: suspected, but never a grace window.
            self._grace_started_at = None
            self._state = (
                QuorumState.RECOVERING
                if self._state is QuorumState.FAIL_CLOSED
                else QuorumState.SUSPECTED_FAILURE
            )
            return self._state

        # >= min independent failures.
        if self._state is QuorumState.FAIL_CLOSED:
            return self._state  # stays failed until health returns
        if self._grace_started_at is None:
            self._grace_started_at = now
            self._state = QuorumState.GRACE_ACTIVE
        elif now - self._grace_started_at >= self._grace:
            self._state = QuorumState.FAIL_CLOSED
        else:
            self._state = QuorumState.GRACE_ACTIVE
        return self._state

    def should_fail_closed(self) -> bool:
        return self._state is QuorumState.FAIL_CLOSED
