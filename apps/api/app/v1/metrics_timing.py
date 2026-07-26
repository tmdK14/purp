"""In-process stage timing for the decision path.

A dependency-free helper for measuring how long named stages take. The risk
engine uses it to time each of the 25 rules; the orchestration task (Task 11)
is meant to reuse the identical :class:`StageTimer` for its execution stages
(sizing, persistence, order placement) so timing is measured the same way
everywhere.

Two layers, deliberately separable:

* :class:`StageTimer` -- a per-operation recorder. ``with timer.measure(name):``
  brackets a stage; the ordered per-stage durations and the running total are
  read back afterwards as milliseconds. This is what produces the ``ms`` values
  the engine writes into ``RiskDecision.rules_evaluated``.
* A process-wide aggregate -- :func:`record_stage` / :func:`snapshot` /
  :func:`reset_metrics` accumulate ``(count, total)`` per stage name across many
  operations. A ``StageTimer`` constructed with ``aggregate=True`` feeds every
  stage it measures into this aggregate under ``"{namespace}.{name}"``.

**No floats anywhere.** A ``perf_counter_ns()`` delta is an ``int`` nanosecond
count; it is converted to milliseconds through :func:`app.v1.money.div`
(``Decimal(ns) / Decimal(1_000_000)``) and quantized, never by float division.

The aggregate is intentionally minimal in-process state guarded by a lock; it is
**not** a metrics backend. A later task may wire :func:`snapshot` to real metrics
(Prometheus, StatsD); nothing here depends on that.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from time import perf_counter_ns
from typing import Iterator

from .money import div, q, qs

# One millisecond is 1_000_000 nanoseconds. Held as a Decimal so the conversion
# runs entirely through the money helpers.
_NS_PER_MS = Decimal(1_000_000)


def ns_to_ms(nanoseconds: int) -> Decimal:
    """Convert a ``perf_counter_ns`` delta to milliseconds, quantized.

    The division goes through :func:`app.v1.money.div` (pinned working precision)
    and is then quantized to the storage scale, so the result is a reproducible
    ``Decimal`` with no float ever created. A negative delta cannot occur from a
    monotonic clock, but is clamped to zero defensively.
    """
    clamped = nanoseconds if nanoseconds > 0 else 0
    return q(div(Decimal(int(clamped)), _NS_PER_MS))


@dataclass
class _Stat:
    """Running count and total nanoseconds for one aggregated stage name."""

    count: int = 0
    total_ns: int = 0


_lock = threading.Lock()
_aggregate: dict[str, _Stat] = {}


def record_stage(name: str, nanoseconds: int) -> None:
    """Add one nanosecond measurement to the process-wide aggregate for ``name``."""
    delta = nanoseconds if nanoseconds > 0 else 0
    with _lock:
        stat = _aggregate.get(name)
        if stat is None:
            stat = _Stat()
            _aggregate[name] = stat
        stat.count += 1
        stat.total_ns += int(delta)


def snapshot() -> dict[str, dict[str, object]]:
    """A JSON-safe view of the aggregate: per stage, ``count``/``total_ms``/``avg_ms``.

    Milliseconds are canonical decimal strings. A later task may forward this to
    a real metrics system; here it is a read-only in-process view.
    """
    with _lock:
        items = [(name, stat.count, stat.total_ns) for name, stat in _aggregate.items()]
    result: dict[str, dict[str, object]] = {}
    for name, count, total_ns in items:
        avg_ns = total_ns // count if count else 0
        result[name] = {
            "count": count,
            "total_ms": qs(ns_to_ms(total_ns)),
            "avg_ms": qs(ns_to_ms(avg_ns)),
        }
    return result


def reset_metrics() -> None:
    """Clear the process-wide aggregate. Intended for tests and cold starts."""
    with _lock:
        _aggregate.clear()


class StageTimer:
    """Records ordered, named stage durations measured on the monotonic clock.

    ``aggregate=True`` additionally feeds each measured stage into the
    process-wide aggregate under ``"{namespace}.{name}"`` (or just ``name`` when
    ``namespace`` is empty), so a caller gets both the per-operation breakdown
    and a rolling cross-operation view for free.
    """

    def __init__(self, *, namespace: str = "", aggregate: bool = False) -> None:
        self._namespace = namespace
        self._aggregate = aggregate
        self._stages: list[tuple[str, int]] = []

    @contextmanager
    def measure(self, name: str) -> Iterator[None]:
        """Bracket a stage; its elapsed nanoseconds are recorded on exit."""
        start = perf_counter_ns()
        try:
            yield
        finally:
            elapsed = perf_counter_ns() - start
            if elapsed < 0:
                elapsed = 0
            self._stages.append((name, elapsed))
            if self._aggregate:
                key = f"{self._namespace}.{name}" if self._namespace else name
                record_stage(key, elapsed)

    def stages_ns(self) -> list[tuple[str, int]]:
        """The ordered ``(name, nanoseconds)`` records, as measured."""
        return list(self._stages)

    def durations_ms(self) -> list[tuple[str, Decimal]]:
        """The ordered ``(name, milliseconds)`` records, quantized."""
        return [(name, ns_to_ms(ns)) for name, ns in self._stages]

    def total_ms(self) -> Decimal:
        """Total elapsed across all measured stages, in quantized milliseconds."""
        total_ns = sum(ns for _, ns in self._stages)
        return ns_to_ms(total_ns)


__all__ = [
    "StageTimer",
    "ns_to_ms",
    "record_stage",
    "snapshot",
    "reset_metrics",
]
