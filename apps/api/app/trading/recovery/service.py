"""Recovery service — manual and automatic (Plan 3 item 8).

Automatic recovery requires **five continuous healthy minutes**; any failed
observation resets the timer. Every gate must hold on every observation:
flat positions, no open/UNKNOWN orders, clean reconciliation, signer and
emergency-controller health, fresh order book, stable venue connectivity,
unchanged strategy/mandate/effective-authorization versions, and (Plan 4,
fail-closed) eligibility + verified email + verified push.

Security, credential, integrity, and compliance incidents ALWAYS require
manual recovery — automatic resume is refused for those regardless of the
stability window.
"""
from __future__ import annotations

from dataclasses import dataclass, fields

_STABILITY_SECONDS = 300.0  # five continuous healthy minutes

# Incident classes that can never auto-recover.
_MANUAL_ONLY = frozenset({"security", "credential", "integrity", "compliance"})


@dataclass(frozen=True, slots=True)
class RecoveryGates:
    positions_flat: bool
    no_open_orders: bool
    no_unknown_orders: bool
    reconciliation_clean: bool
    signer_healthy: bool
    emergency_controller_healthy: bool
    order_book_fresh: bool
    venue_stable: bool
    strategy_version_unchanged: bool
    mandate_version_unchanged: bool
    effective_version_unchanged: bool
    eligible: bool           # Plan 4 fail-closed
    email_ready: bool        # Plan 4 fail-closed
    push_ready: bool         # Plan 4 fail-closed

    def all_pass(self) -> bool:
        return all(getattr(self, f.name) for f in fields(self))

    def failing(self) -> tuple[str, ...]:
        return tuple(f.name for f in fields(self) if not getattr(self, f.name))


@dataclass(frozen=True, slots=True)
class RecoveryDecision:
    can_resume: bool
    mode: str            # 'manual' | 'automatic'
    reason: str


class RecoveryService:
    """Tracks the continuous-healthy window per agent (monotonic ``now``)."""

    def __init__(self, *, stability_seconds: float = _STABILITY_SECONDS) -> None:
        self._stability = stability_seconds
        self._healthy_since: dict[str, float] = {}
        self._last_now: dict[str, float] = {}

    def observe(self, agent_id: str, gates: RecoveryGates, now: float) -> None:
        prev = self._last_now.get(agent_id)
        if prev is not None and now < prev:
            raise ValueError("recovery observations must be monotonic")
        self._last_now[agent_id] = now
        if gates.all_pass():
            self._healthy_since.setdefault(agent_id, now)
        else:
            # Any failed gate resets the continuous-healthy window.
            self._healthy_since.pop(agent_id, None)

    def evaluate(
        self, agent_id: str, now: float, *, mode: str = "automatic",
        incident_class: str = "",
    ) -> RecoveryDecision:
        if incident_class in _MANUAL_ONLY:
            return RecoveryDecision(
                can_resume=False, mode="manual",
                reason=f"{incident_class} incidents require manual recovery",
            )
        if mode == "manual":
            # Owner-initiated: allowed only if the agent is currently fully healthy.
            healthy = agent_id in self._healthy_since
            return RecoveryDecision(
                can_resume=healthy, mode="manual",
                reason="manual resume" if healthy else "gates not all healthy",
            )
        since = self._healthy_since.get(agent_id)
        if since is None:
            return RecoveryDecision(False, "automatic", "no continuous-healthy window")
        elapsed = now - since
        if elapsed >= self._stability:
            return RecoveryDecision(True, "automatic", "five healthy minutes elapsed")
        return RecoveryDecision(
            False, "automatic", f"only {elapsed:.0f}s of the required {self._stability:.0f}s",
        )
