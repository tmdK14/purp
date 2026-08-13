"""Restart-safe loop driver tests (Plan 3). Offline, deterministic.

Covers: every agent is stepped; a raising agent never starves the others; the
loop sleeps by the SHORTEST retry delay (floored at min_interval); it stops on
the stop predicate; and it NEVER exits on an operational error.
"""
from __future__ import annotations

from app.controller import StepOutcome
from app.health_quorum import QuorumState
from app.loop import _next_delay_ms, run_forever, run_once


def _outcome(retry_delay_ms: int = 0) -> StepOutcome:
    return StepOutcome(
        quorum_state=QuorumState.HEALTHY,
        action="none",
        status="NONE",
        attempt_number=0,
        retry_delay_ms=retry_delay_ms,
        reason="test",
        submission_ref=None,
        cancel_failures=0,
    )


class FakeController:
    def __init__(self, *, delays=None, raise_for=()):
        self.calls: list[tuple[str, float]] = []
        self._delays = delays or {}
        self._raise_for = set(raise_for)

    def step(self, agent_id: str, now: float) -> StepOutcome:
        self.calls.append((agent_id, now))
        if agent_id in self._raise_for:
            raise RuntimeError("operational fault in step")
        return _outcome(self._delays.get(agent_id, 0))


# ------------------------------------------------------------------- run_once
def test_run_once_steps_every_agent():
    ctrl = FakeController()
    outcomes = run_once(ctrl, ["a", "b", "c"], now=1.0)
    assert len(outcomes) == 3
    assert [c[0] for c in ctrl.calls] == ["a", "b", "c"]
    assert all(c[1] == 1.0 for c in ctrl.calls)


def test_run_once_continues_past_a_raising_agent():
    ctrl = FakeController(raise_for={"b"})
    outcomes = run_once(ctrl, ["a", "b", "c"], now=2.0)
    # b raised and was skipped, but a and c were still stepped.
    assert [c[0] for c in ctrl.calls] == ["a", "b", "c"]
    assert len(outcomes) == 2


# --------------------------------------------------------------- _next_delay_ms
def test_next_delay_uses_shortest_positive_delay():
    outcomes = [_outcome(2000), _outcome(800), _outcome(0)]
    assert _next_delay_ms(outcomes, min_interval_ms=500) == 800


def test_next_delay_is_floored_at_min_interval():
    outcomes = [_outcome(100), _outcome(0)]
    assert _next_delay_ms(outcomes, min_interval_ms=500) == 500


def test_next_delay_uses_idle_interval_when_no_retry_requested():
    """A healthy sweep must back off to the idle cadence, not the floor.

    The floor paces an ACTIVE incident. Using it while idle polls the venue
    several times a second forever, which exhausts the per-IP rate budget and
    starves the reads a real incident depends on.
    """
    assert _next_delay_ms([_outcome(0)], min_interval_ms=500, idle_interval_ms=15000) == 15000
    assert _next_delay_ms([], min_interval_ms=500, idle_interval_ms=15000) == 15000
    # The floor still wins if it is somehow larger than the idle cadence.
    assert _next_delay_ms([], min_interval_ms=20000, idle_interval_ms=15000) == 20000


# ----------------------------------------------------------------- run_forever
def test_run_forever_sleeps_by_shortest_retry_delay():
    ctrl = FakeController(delays={"a": 2000, "b": 800})
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def stop() -> bool:
        return len(sleeps) >= 1  # stop after exactly one cycle

    run_forever(ctrl, ["a", "b"], clock=lambda: 10.0, sleep=sleep, stop=stop)
    assert sleeps == [0.8]  # 800 ms, the shortest positive delay


def test_run_forever_stops_immediately_when_stop_true():
    ctrl = FakeController()
    sleeps: list[float] = []
    run_forever(
        ctrl, ["a"], clock=lambda: 0.0, sleep=sleeps.append, stop=lambda: True
    )
    assert ctrl.calls == []
    assert sleeps == []


def test_run_forever_uses_monotonic_clock_reading_per_cycle():
    ctrl = FakeController()
    ticks = iter([100.0, 101.0, 102.0])
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def stop() -> bool:
        return len(sleeps) >= 2

    run_forever(ctrl, ["a"], clock=lambda: next(ticks), sleep=sleep, stop=stop)
    # now values fed to the controller are the monotonic clock readings.
    assert [c[1] for c in ctrl.calls] == [100.0, 101.0]


def test_run_forever_never_exits_on_operational_error():
    # Every step raises; the loop must keep cycling until stop, never propagate.
    ctrl = FakeController(raise_for={"a"})
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def stop() -> bool:
        return len(sleeps) >= 3

    run_forever(ctrl, ["a"], clock=lambda: 1.0, sleep=sleep, stop=stop)
    # Three cycles ran despite every step raising; each slept the min interval.
    assert len(ctrl.calls) == 3
    assert sleeps == [0.5, 0.5, 0.5]
