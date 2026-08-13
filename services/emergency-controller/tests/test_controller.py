"""Runtime tests for the emergency controller (Plan 3).

Offline, deterministic, no network. Exercises the fail-closed discipline of
:class:`app.controller.EmergencyController` against in-memory fakes.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.controller import EmergencyController, StepOutcome
from app.health_quorum import HealthQuorum, QuorumState
from app.ports import (
    ExitState,
    HealthObservation,
    InMemoryIncidentStore,
)
from app.runner import ExitStatus

AGENT = "agent-1"

# Two independent provider groups ("signer" and "purp") plus a monitoring path.
_PATH_GROUPS = {"signer": "signer", "auth": "purp", "monitor": "monitor"}


# --------------------------------------------------------------------------- #
# Fakes                                                                        #
# --------------------------------------------------------------------------- #
class FakeProbe:
    def __init__(self, observations=None, *, raises: bool = False) -> None:
        self._observations = observations or {}
        self._raises = raises
        self.calls = 0

    def probe(self, now: float):
        self.calls += 1
        if self._raises:
            raise RuntimeError("probe backend unreachable")
        return dict(self._observations)


class FakeVenue:
    def __init__(
        self,
        *,
        position=Decimal("0.5"),
        reference_price=Decimal("2000.00"),
        book_is_fresh=True,
        unknown=False,
        open_ids=(),
        read_raises=False,
        list_raises=False,
    ) -> None:
        self._position = position
        self._reference_price = reference_price
        self._book_is_fresh = book_is_fresh
        self._unknown = unknown
        self._open_ids = list(open_ids)
        self._read_raises = read_raises
        self._list_raises = list_raises
        self.read_calls = 0

    def reconciled_position(self, agent_id):
        self.read_calls += 1
        if self._read_raises:
            raise RuntimeError("venue read failure")
        return self._position

    def reference_price(self, agent_id):
        if self._read_raises:
            raise RuntimeError("venue read failure")
        return self._reference_price

    def book_is_fresh(self, agent_id):
        return self._book_is_fresh

    def unknown_order_outstanding(self, agent_id):
        return self._unknown

    def open_order_ids(self, agent_id):
        if self._list_raises:
            raise RuntimeError("cannot list orders")
        return list(self._open_ids)


class FakeSigner:
    def __init__(
        self,
        *,
        available=True,
        cancel_raises=False,
        submit_raises=False,
        submit_ref="venue-ref-1",
    ) -> None:
        self._available = available
        self._cancel_raises = cancel_raises
        self._submit_raises = submit_raises
        self._submit_ref = submit_ref
        self.cancelled: list[str] = []
        self.submitted: list[object] = []

    def is_available(self):
        return self._available

    def cancel_order(self, agent_id, venue_order_id):
        if self._cancel_raises:
            raise RuntimeError("cancel failed")
        self.cancelled.append(venue_order_id)

    def submit_reduce_only(self, agent_id, plan):
        if self._submit_raises:
            raise RuntimeError("submit failed")
        self.submitted.append(plan)
        return self._submit_ref


def _build(
    probe,
    venue,
    signer,
    store=None,
    quorum=None,
) -> EmergencyController:
    return EmergencyController(
        probe=probe,
        venue=venue,
        signer=signer,
        store=store or InMemoryIncidentStore(),
        quorum=quorum or HealthQuorum(grace_seconds=45.0, path_groups=_PATH_GROUPS),
        normal_slippage_bps=Decimal("30"),
        max_emergency_slippage_bps=Decimal("150"),
        size_decimals=4,
        price_decimals=2,
        monitoring_path="monitor",
    )


def _critical_probe():
    """A probe whose observation trips the critical fail-closed bypass at now=0."""
    return FakeProbe({"signer": HealthObservation(healthy=False, critical=True)})


# --------------------------------------------------------------------------- #
# Quorum-gated: no action while healthy                                        #
# --------------------------------------------------------------------------- #
def test_healthy_quorum_takes_no_position_action():
    venue = FakeVenue()
    signer = FakeSigner()
    ctrl = _build(
        FakeProbe(
            {
                "signer": HealthObservation(healthy=True),
                "auth": HealthObservation(healthy=True),
            }
        ),
        venue,
        signer,
    )
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.action == "none"
    assert outcome.status == "NONE"
    assert outcome.submission_ref is None
    # Nothing touched the venue position or the signer.
    assert venue.read_calls == 0
    assert signer.submitted == []
    assert signer.cancelled == []


# --------------------------------------------------------------------------- #
# 45s continuous failure across two independent groups -> fail-closed cycle    #
# --------------------------------------------------------------------------- #
def test_sustained_dual_failure_triggers_flatten_cycle():
    venue = FakeVenue(open_ids=["o1"])
    signer = FakeSigner()
    ctrl = _build(
        FakeProbe(
            {
                "signer": HealthObservation(healthy=False),
                "auth": HealthObservation(healthy=False),
            }
        ),
        venue,
        signer,
    )
    # t=0: grace opens, no action yet.
    first = ctrl.step(AGENT, now=0.0)
    assert first.quorum_state is QuorumState.GRACE_ACTIVE
    assert first.action == "none"
    assert signer.submitted == []
    # t=45: sustained failure -> fail closed -> cancel then flatten.
    second = ctrl.step(AGENT, now=45.0)
    assert second.quorum_state is QuorumState.FAIL_CLOSED
    assert second.action == "flatten"
    assert second.status == ExitStatus.INCOMPLETE
    assert signer.cancelled == ["o1"]
    assert len(signer.submitted) == 1


# --------------------------------------------------------------------------- #
# Critical bypass acts immediately                                            #
# --------------------------------------------------------------------------- #
def test_critical_observation_bypasses_grace_and_acts():
    venue = FakeVenue()
    signer = FakeSigner()
    ctrl = _build(_critical_probe(), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.quorum_state is QuorumState.FAIL_CLOSED
    assert outcome.action == "flatten"
    assert len(signer.submitted) == 1


# --------------------------------------------------------------------------- #
# Hard invariants: BLOCKED, zero submits                                       #
# --------------------------------------------------------------------------- #
def test_unknown_order_blocks_all_submits():
    venue = FakeVenue(unknown=True)
    signer = FakeSigner()
    ctrl = _build(_critical_probe(), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.status == ExitStatus.BLOCKED
    assert outcome.submission_ref is None
    assert signer.submitted == []


def test_signer_unavailable_blocks_all_submits():
    venue = FakeVenue()
    signer = FakeSigner(available=False)
    ctrl = _build(_critical_probe(), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.status == ExitStatus.BLOCKED
    assert outcome.submission_ref is None
    assert signer.submitted == []


def test_stale_book_blocks_all_submits():
    venue = FakeVenue(book_is_fresh=False)
    signer = FakeSigner()
    ctrl = _build(_critical_probe(), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.status == ExitStatus.BLOCKED
    assert outcome.submission_ref is None
    assert signer.submitted == []


def test_missing_reference_price_is_treated_as_stale_and_blocks():
    venue = FakeVenue(reference_price=None)  # None must be stale, never guessed
    signer = FakeSigner()
    ctrl = _build(_critical_probe(), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.status == ExitStatus.BLOCKED
    assert outcome.submission_ref is None
    assert signer.submitted == []


# --------------------------------------------------------------------------- #
# Happy path: reduce-only submit within ceiling, attempt recorded             #
# --------------------------------------------------------------------------- #
def test_happy_path_submits_reduce_only_within_ceiling():
    venue = FakeVenue(position=Decimal("0.5"))
    signer = FakeSigner(submit_ref="ref-abc")
    store = InMemoryIncidentStore()
    ctrl = _build(_critical_probe(), venue, signer, store=store)
    outcome = ctrl.step(AGENT, now=0.0)

    assert outcome.status == ExitStatus.INCOMPLETE
    assert outcome.action == "flatten"
    assert outcome.submission_ref == "ref-abc"
    assert len(signer.submitted) == 1
    plan = signer.submitted[0]
    assert plan.reduce_only is True
    assert plan.slippage_bps <= Decimal("150")
    # Attempt recorded and attempt_number advanced/persisted.
    attempts = store.attempts(AGENT)
    assert any(a.kind == "submit" and a.submission_ref == "ref-abc" for a in attempts)
    assert outcome.attempt_number == 1
    assert store.load_state(AGENT).status == ExitStatus.INCOMPLETE
    assert store.load_state(AGENT).attempt_number == 1


# --------------------------------------------------------------------------- #
# Submit raising keeps incident EMERGENCY_EXIT_INCOMPLETE                      #
# --------------------------------------------------------------------------- #
def test_submit_failure_keeps_incident_incomplete():
    venue = FakeVenue()
    signer = FakeSigner(submit_raises=True)
    store = InMemoryIncidentStore()
    ctrl = _build(_critical_probe(), venue, signer, store=store)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.status == ExitStatus.INCOMPLETE
    assert outcome.submission_ref is None
    state = store.load_state(AGENT)
    assert state.status == ExitStatus.INCOMPLETE
    assert state.status != ExitStatus.COMPLETE


# --------------------------------------------------------------------------- #
# Restart-safety: a fresh controller over the same store resumes attempt       #
# --------------------------------------------------------------------------- #
def test_restart_safety_resumes_attempt_number():
    store = InMemoryIncidentStore()

    venue1 = FakeVenue()
    signer1 = FakeSigner()
    ctrl1 = _build(_critical_probe(), venue1, signer1, store=store)
    first = ctrl1.step(AGENT, now=0.0)
    assert first.attempt_number == 1

    # Brand-new controller instance (simulated restart), same durable store.
    venue2 = FakeVenue()
    signer2 = FakeSigner()
    ctrl2 = _build(_critical_probe(), venue2, signer2, store=store)
    second = ctrl2.step(AGENT, now=0.0)
    # Resumed from persisted attempt_number 1 -> planned as attempt 1, saved 2.
    submit_attempts = [a for a in store.attempts(AGENT) if a.kind == "submit"]
    assert submit_attempts[-1].attempt_number == 1
    assert second.attempt_number == 2


# --------------------------------------------------------------------------- #
# Cancel failure does not abort flattening                                    #
# --------------------------------------------------------------------------- #
def test_cancel_failure_does_not_abort_flatten():
    venue = FakeVenue(open_ids=["o1", "o2"])
    signer = FakeSigner(cancel_raises=True)
    ctrl = _build(_critical_probe(), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.cancel_failures == 2
    # Flatten still proceeded and submitted despite cancel failures.
    assert outcome.submission_ref is not None
    assert len(signer.submitted) == 1


# --------------------------------------------------------------------------- #
# Probe raising is treated as unhealthy monitoring, not healthy               #
# --------------------------------------------------------------------------- #
def test_probe_raising_is_unhealthy_not_healthy():
    venue = FakeVenue()
    signer = FakeSigner()
    ctrl = _build(FakeProbe(raises=True), venue, signer)
    outcome = ctrl.step(AGENT, now=0.0)
    # A raising probe is one unhealthy monitoring path: never healthy, never a
    # crash, and a single path never flattens on its own.
    assert outcome.quorum_state is not QuorumState.HEALTHY
    assert outcome.quorum_state is not QuorumState.FAIL_CLOSED
    assert outcome.action == "none"
    assert signer.submitted == []


# --------------------------------------------------------------------------- #
# Position reaching zero -> COMPLETE and incident cleared                      #
# --------------------------------------------------------------------------- #
def test_flat_position_marks_complete_and_clears_incident():
    venue = FakeVenue(position=Decimal("0"))
    signer = FakeSigner()
    store = InMemoryIncidentStore()
    ctrl = _build(_critical_probe(), venue, signer, store=store)
    outcome = ctrl.step(AGENT, now=0.0)
    assert outcome.status == ExitStatus.COMPLETE
    assert signer.submitted == []
    assert store.load_state(AGENT).status == ExitStatus.COMPLETE


# --------------------------------------------------------------------------- #
# Venue read failure fails closed without crashing the loop                   #
# --------------------------------------------------------------------------- #
def test_venue_read_failure_fails_closed_without_escaping():
    venue = FakeVenue(read_raises=True)
    signer = FakeSigner()
    store = InMemoryIncidentStore()
    ctrl = _build(_critical_probe(), venue, signer, store=store)
    outcome = ctrl.step(AGENT, now=0.0)  # must not raise
    assert outcome.status == ExitStatus.INCOMPLETE
    assert outcome.submission_ref is None
    assert store.load_state(AGENT).status == ExitStatus.INCOMPLETE


def test_step_returns_typed_outcome():
    ctrl = _build(_critical_probe(), FakeVenue(), FakeSigner())
    assert isinstance(ctrl.step(AGENT, now=0.0), StepOutcome)
