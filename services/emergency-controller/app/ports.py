"""Port contracts for the emergency controller runtime (Plan 3).

The controller's *decision core* (``health_quorum`` + ``runner``) is pure. To
actually run it against real money we need side-effecting collaborators: a
health probe, authoritative venue reads, the isolated signer's control plane,
and durable incident storage. This module defines those collaborators as
:class:`~typing.Protocol` contracts only -- there is **no** networking, database,
or ``httpx``/DB import at module load, and every default implementation
*refuses* rather than fabricates.

Fail-closed discipline is the whole point of this file:

* :class:`UnavailableHealthProbe` reports the monitoring source itself as
  unhealthy (never healthy) so a missing probe can never look "all clear".
* :class:`UnavailableVenueReads` refuses to answer -- a controller that cannot
  read authoritative position/pricing must not guess.
* :class:`UnavailableSigner` reports ``is_available() is False`` and raises on
  any attempt to cancel or submit, so signing is never bypassed.
* :class:`InMemoryIncidentStore` is the *only* usable default and is explicitly
  **non-durable** -- acceptable for tests and local bootstrap, never for a real
  deployment (an incident must survive a process restart).

Only stdlib is imported here.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Protocol, Sequence, runtime_checkable

__all__ = [
    "ControllerPortUnavailable",
    "HealthObservation",
    "ExitState",
    "ExitAttempt",
    "HealthProbePort",
    "VenueReadPort",
    "SignerControlPort",
    "IncidentStorePort",
    "UnavailableHealthProbe",
    "UnavailableVenueReads",
    "UnavailableSigner",
    "InMemoryIncidentStore",
]


class ControllerPortUnavailable(RuntimeError):
    """A required controller port is not wired.

    Raised by the fail-closed default adapters. The controller treats it (like
    any operational failure) as a safe-stop / retry signal -- it never falls
    back to guessing position, price, or signing.
    """


@dataclass(frozen=True, slots=True)
class HealthObservation:
    """A single health path's status as seen by the probe.

    ``critical`` marks an integrity/credential incident that must bypass the
    45-second grace window and fail closed immediately.
    """

    healthy: bool
    critical: bool = False


@dataclass(frozen=True, slots=True)
class ExitState:
    """Persisted, restart-safe state of an agent's emergency exit.

    ``status`` is one of :class:`app.runner.ExitStatus` values. ``attempt_number``
    is resumed across process restarts so backoff/widening never restarts from
    zero. ``last_reason`` is a sanitized human-readable note (never a secret).
    """

    status: str
    attempt_number: int
    last_reason: str


@dataclass(frozen=True, slots=True)
class ExitAttempt:
    """An audit record of one thing the controller did during a fail-closed cycle.

    ``kind`` is ``"submit"`` (a reduce-only exit was sent) or ``"cancel_failed"``
    (an open-order cancel raised and was tolerated so flattening could proceed).
    ``reason`` is sanitized; ``submission_ref`` is the venue submission reference
    for a successful submit.
    """

    kind: str
    attempt_number: int
    reason: str
    submission_ref: str | None = None


@runtime_checkable
class HealthProbePort(Protocol):
    """Reads the current health of every monitored path.

    Returns a mapping of health-path name -> :class:`HealthObservation`. Keys
    must match the paths configured in the :class:`~app.health_quorum.HealthQuorum`.
    A probe that cannot reach its sources should raise; the controller treats a
    raising probe as an unhealthy *monitoring* path, never as healthy.
    """

    def probe(self, now: float) -> Mapping[str, HealthObservation]:
        ...


@runtime_checkable
class VenueReadPort(Protocol):
    """Authoritative reconciled reads from the venue.

    Everything here is the *reconciled* truth the controller flattens against.
    ``reference_price`` returns ``None`` when no fresh mark/book is available --
    the controller must treat that as a stale/unusable book and refuse to trade,
    never as a usable price.
    """

    def reconciled_position(self, agent_id: str) -> Decimal:
        ...

    def reference_price(self, agent_id: str) -> Decimal | None:
        ...

    def book_is_fresh(self, agent_id: str) -> bool:
        ...

    def unknown_order_outstanding(self, agent_id: str) -> bool:
        ...

    def open_order_ids(self, agent_id: str) -> Sequence[str]:
        ...


@runtime_checkable
class SignerControlPort(Protocol):
    """The isolated signer's control plane.

    The controller holds no credential and signs nothing itself; it asks the
    signer to cancel resting orders and to submit bounded reduce-only exits.
    ``submit_reduce_only`` returns an opaque venue submission reference.
    """

    def is_available(self) -> bool:
        ...

    def cancel_order(self, agent_id: str, venue_order_id: str) -> None:
        ...

    def submit_reduce_only(self, agent_id: str, plan: object) -> str:
        ...


@runtime_checkable
class IncidentStorePort(Protocol):
    """Durable, restart-safe incident storage.

    ``load_state`` returns the last persisted :class:`ExitState` (or ``None`` for
    a fresh incident) so a restarted controller resumes ``attempt_number``.
    ``record_attempt`` appends an audit trail of every action taken.
    """

    def load_state(self, agent_id: str) -> ExitState | None:
        ...

    def save_state(self, agent_id: str, state: ExitState) -> None:
        ...

    def record_attempt(self, agent_id: str, attempt: ExitAttempt) -> None:
        ...


# --------------------------------------------------------------------------- #
# Fail-closed default implementations.                                         #
# Every default REFUSES rather than fabricates. No network, no DB, no import   #
# of httpx/db at module load.                                                  #
# --------------------------------------------------------------------------- #


class UnavailableHealthProbe:
    """A health probe that reports its own monitoring source as unhealthy.

    Returns a single unhealthy, non-critical observation for a designated
    monitoring path. This is deliberately *not* "all healthy": an unwired probe
    must never make the quorum believe the platform is fine. On its own a single
    monitoring path never flattens (see :class:`~app.health_quorum.HealthQuorum`).
    """

    def __init__(self, monitoring_path: str = "monitor") -> None:
        self._monitoring_path = monitoring_path

    def probe(self, now: float) -> Mapping[str, HealthObservation]:
        return {self._monitoring_path: HealthObservation(healthy=False, critical=False)}


class UnavailableVenueReads:
    """Venue reads that refuse to answer.

    A controller that cannot read authoritative position/pricing must not guess.
    Every method raises :class:`ControllerPortUnavailable`.
    """

    def _refuse(self) -> Decimal:
        raise ControllerPortUnavailable(
            "venue reads are not wired; refusing to fabricate reconciled state"
        )

    def reconciled_position(self, agent_id: str) -> Decimal:
        return self._refuse()

    def reference_price(self, agent_id: str) -> Decimal | None:
        return self._refuse()

    def book_is_fresh(self, agent_id: str) -> bool:
        return self._refuse()

    def unknown_order_outstanding(self, agent_id: str) -> bool:
        return self._refuse()

    def open_order_ids(self, agent_id: str) -> Sequence[str]:
        return self._refuse()


class UnavailableSigner:
    """A signer control plane that is unavailable and refuses to act.

    ``is_available()`` is ``False`` (so the exit planner BLOCKS rather than
    submitting), and any cancel/submit raises -- signing is never bypassed.
    """

    def is_available(self) -> bool:
        return False

    def cancel_order(self, agent_id: str, venue_order_id: str) -> None:
        raise ControllerPortUnavailable(
            "signer is not wired; refusing to cancel (never bypass signing)"
        )

    def submit_reduce_only(self, agent_id: str, plan: object) -> str:
        raise ControllerPortUnavailable(
            "signer is not wired; refusing to submit (never bypass signing)"
        )


class InMemoryIncidentStore:
    """Non-durable incident store for tests and local bootstrap ONLY.

    WARNING: state lives in process memory and is LOST on restart, which defeats
    the restart-safety guarantee. A real deployment MUST provide a durable
    (database-backed) :class:`IncidentStorePort` instead. It is documented and
    named loudly so it cannot be mistaken for a production adapter.
    """

    def __init__(self) -> None:
        self._states: dict[str, ExitState] = {}
        self._attempts: dict[str, list[ExitAttempt]] = {}

    def load_state(self, agent_id: str) -> ExitState | None:
        return self._states.get(agent_id)

    def save_state(self, agent_id: str, state: ExitState) -> None:
        self._states[agent_id] = state

    def record_attempt(self, agent_id: str, attempt: ExitAttempt) -> None:
        self._attempts.setdefault(agent_id, []).append(attempt)

    def attempts(self, agent_id: str) -> list[ExitAttempt]:
        """Test/bootstrap helper: the recorded audit trail for ``agent_id``."""
        return list(self._attempts.get(agent_id, []))
