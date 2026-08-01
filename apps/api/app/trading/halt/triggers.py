"""Halt trigger taxonomy and response profiles (Plan 3 item 7 / §10).

Maps every halt trigger to a deterministic response profile. Corrections
applied per the approved directive:

- **UNKNOWN execution** blocks new position-changing orders and requires
  reconciliation, but does NOT auto-flatten — flattening begins only once
  authoritative state confirms exposure (or a separate critical trigger fires).
- **Notification degradation** blocks new mainnet agents, reactivation, and
  additional-risk deployment, but does NOT flatten an otherwise-healthy
  position.
- **Venue / order-book unavailability** may halt, but emergency orders must not
  be generated from stale pricing (the exit loop enforces this), so these
  triggers pause and do not themselves start a flatten from stale data.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class HaltTrigger(StrEnum):
    USER_KILL_SWITCH = "USER_KILL_SWITCH"
    PURP_KILL_SWITCH = "PURP_KILL_SWITCH"
    DAILY_LOSS_BREACH = "DAILY_LOSS_BREACH"
    DRAWDOWN_BREACH = "DRAWDOWN_BREACH"
    RECONCILIATION_MISMATCH = "RECONCILIATION_MISMATCH"
    UNKNOWN_EXECUTION = "UNKNOWN_EXECUTION"
    STALE_MARKET_DATA = "STALE_MARKET_DATA"
    SIGNER_INTEGRITY_FAILURE = "SIGNER_INTEGRITY_FAILURE"
    CREDENTIAL_COMPROMISE = "CREDENTIAL_COMPROMISE"
    UNAUTHORIZED_MANDATE_MUTATION = "UNAUTHORIZED_MANDATE_MUTATION"
    LIGHTER_OUTAGE = "LIGHTER_OUTAGE"
    ROBINHOOD_CHAIN_DISRUPTION = "ROBINHOOD_CHAIN_DISRUPTION"
    NOTIFICATION_DEGRADATION = "NOTIFICATION_DEGRADATION"
    ELIGIBILITY_FAILURE = "ELIGIBILITY_FAILURE"
    SUSTAINED_AUTH_FAILURE = "SUSTAINED_AUTH_FAILURE"
    IMPOSSIBLE_EXPOSURE = "IMPOSSIBLE_EXPOSURE"


@dataclass(frozen=True, slots=True)
class HaltProfile:
    severity: str
    pause_new_exposure: bool
    cancel_orders: bool
    bypass_grace: bool
    start_flatten: bool
    requires_manual_recovery: bool
    blocks_new_mainnet: bool = False


_CRIT = "critical"
_WARN = "warning"

_PROFILES: dict[HaltTrigger, HaltProfile] = {
    HaltTrigger.USER_KILL_SWITCH: HaltProfile(_CRIT, True, True, True, True, False),
    HaltTrigger.PURP_KILL_SWITCH: HaltProfile(_CRIT, True, True, True, True, False),
    HaltTrigger.DAILY_LOSS_BREACH: HaltProfile(_CRIT, True, True, False, True, False),
    HaltTrigger.DRAWDOWN_BREACH: HaltProfile(_CRIT, True, True, False, True, True),
    HaltTrigger.RECONCILIATION_MISMATCH: HaltProfile(_CRIT, True, True, False, False, True),
    # UNKNOWN: block + require reconciliation, but NO auto-flatten.
    HaltTrigger.UNKNOWN_EXECUTION: HaltProfile(_CRIT, True, False, False, False, True),
    # Stale data / venue outage: pause, never flatten from stale pricing.
    HaltTrigger.STALE_MARKET_DATA: HaltProfile(_WARN, True, False, False, False, False),
    HaltTrigger.SIGNER_INTEGRITY_FAILURE: HaltProfile(_CRIT, True, True, True, True, False),
    HaltTrigger.CREDENTIAL_COMPROMISE: HaltProfile(_CRIT, True, True, True, True, True),
    HaltTrigger.UNAUTHORIZED_MANDATE_MUTATION: HaltProfile(_CRIT, True, True, True, True, True),
    HaltTrigger.LIGHTER_OUTAGE: HaltProfile(_CRIT, True, False, False, False, False),
    HaltTrigger.ROBINHOOD_CHAIN_DISRUPTION: HaltProfile(_CRIT, True, False, False, False, False),
    # Notification degradation: blocks new mainnet/reactivation, no flatten,
    # does not pause healthy positions, no manual-recovery requirement of itself.
    HaltTrigger.NOTIFICATION_DEGRADATION: HaltProfile(
        _WARN, pause_new_exposure=False, cancel_orders=False, bypass_grace=False,
        start_flatten=False, requires_manual_recovery=False, blocks_new_mainnet=True,
    ),
    HaltTrigger.ELIGIBILITY_FAILURE: HaltProfile(_CRIT, True, True, False, True, True),
    HaltTrigger.SUSTAINED_AUTH_FAILURE: HaltProfile(_CRIT, True, True, False, True, False),
    HaltTrigger.IMPOSSIBLE_EXPOSURE: HaltProfile(_CRIT, True, True, True, True, True),
}


def halt_profile(trigger: HaltTrigger) -> HaltProfile:
    return _PROFILES[trigger]


def all_triggers_have_profiles() -> bool:
    return set(_PROFILES) == set(HaltTrigger)
