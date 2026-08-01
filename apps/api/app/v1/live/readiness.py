"""Authoritative readiness aggregator (Plan 5, Decision P4).

Returns three distinct, server-authoritative concepts the UI renders directly and
never derives from local booleans:

- ``lifecycle_state``  — the core trading lifecycle (``AgentState``).
- ``readiness_state``  — READY / BLOCKED for the requested environment.
- ``display_state``    — a derived presentation state (e.g. ``MAINNET_BLOCKED``)
  from the readiness aggregation + requested environment.

Every blocker is returned individually with a stable code, status, evidence
reference, last-checked timestamp, whether it is externally verifiable, whether
it is BLOCKED_REQUIRED, and whether user action is available. External /
BLOCKED_REQUIRED gates default to BLOCKED and can never be satisfied by a config
or frontend flag.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Optional


class BlockerStatus(StrEnum):
    SATISFIED = "SATISFIED"
    BLOCKED = "BLOCKED"
    PENDING = "PENDING"
    UNKNOWN = "UNKNOWN"


class ReadinessState(StrEnum):
    READY = "READY"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class Blocker:
    code: str
    status: BlockerStatus
    evidence_ref: Optional[str] = None
    last_checked: Optional[datetime] = None
    externally_verifiable: bool = False
    blocked_required: bool = False
    user_action_available: bool = False


# The mainnet-readiness gate set. External / BLOCKED_REQUIRED gates are marked so
# the UI shows them distinctly and they can never be locally satisfied.
MAINNET_GATE_CODES: tuple[tuple[str, bool, bool], ...] = (
    # (code, externally_verifiable, blocked_required)
    ("GCP_SIGNER_DEPLOYMENT", True, True),
    ("GCP_EMERGENCY_CONTROLLER_DEPLOYMENT", True, True),
    ("GCP_EMERGENCY_GATEWAY_DEPLOYMENT", True, True),
    ("CLOUD_KMS_CONFIGURATION", True, True),
    ("SIGNING_DOMAIN_VERIFICATION", True, True),
    ("PROTECTED_ORDER_TESTNET_EVIDENCE", True, True),
    ("POSTGRES_MIGRATION_VERIFICATION", True, True),
    ("VERIFIED_CONTRACT_REGISTRY", True, True),
    ("DEPOSIT_FUNCTIONALITY", True, True),
    ("ELIGIBILITY_APPROVED", False, False),
    ("EMAIL_VERIFIED", False, False),
    ("PUSH_VERIFIED", False, False),
    ("SIGNER_POLICY_ACTIVE", False, False),
    ("CREDENTIAL_REGISTRATION", True, True),
    ("RECONCILIATION_CLEAN", False, False),
    ("NO_UNKNOWN_ORDER", False, False),
    ("CURRENT_STRATEGY_VERSION", False, False),
    ("CURRENT_MANDATE_VERSION", False, False),
    ("EFFECTIVE_RISK_AUTHORIZATION", False, False),
    ("CREATION_FEE_SETTLED", False, False),
    ("LEGAL_COMPLIANCE_APPROVAL", True, True),
    ("PLATFORM_LAUNCH_GATE", True, True),
)


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    lifecycle_state: str
    readiness_state: ReadinessState
    display_state: str
    environment: str
    blockers: tuple[Blocker, ...]

    @property
    def unmet(self) -> tuple[Blocker, ...]:
        return tuple(b for b in self.blockers if b.status is not BlockerStatus.SATISFIED)


# Lifecycle states that are runtime/operational and independent of launch
# readiness — a readiness "block" never overrides these in display_state.
_RUNTIME_STATES = frozenset(
    {"ACTIVE", "PAUSING", "EMERGENCY_EXIT", "EMERGENCY_EXIT_INCOMPLETE",
     "HALTED", "RECOVERING", "REVOKED", "ERROR", "ARCHIVED"}
)


def aggregate_readiness(
    *,
    lifecycle_state: str,
    requested_environment: str,
    satisfied_gates: frozenset[str],
    evidence: Optional[dict[str, str]] = None,
    now: Optional[datetime] = None,
) -> ReadinessReport:
    """Build the authoritative readiness report.

    ``satisfied_gates`` is the set of gate codes proven satisfied by authoritative
    records. Any gate not in the set is BLOCKED (fail closed). External /
    BLOCKED_REQUIRED gates stay BLOCKED unless proven by recorded external
    evidence — a config/frontend flag can never place them in ``satisfied_gates``.
    """
    evidence = evidence or {}
    blockers: list[Blocker] = []
    for code, ext, req in MAINNET_GATE_CODES:
        satisfied = code in satisfied_gates
        blockers.append(
            Blocker(
                code=code,
                status=BlockerStatus.SATISFIED if satisfied else BlockerStatus.BLOCKED,
                evidence_ref=evidence.get(code),
                last_checked=now,
                externally_verifiable=ext,
                blocked_required=req,
                user_action_available=(not ext) and (not satisfied),
            )
        )

    all_satisfied = all(b.status is BlockerStatus.SATISFIED for b in blockers)
    readiness_state = ReadinessState.READY if all_satisfied else ReadinessState.BLOCKED

    # display_state derivation (P4): runtime states pass through; otherwise a
    # mainnet request that is not READY presents as MAINNET_BLOCKED.
    if lifecycle_state in _RUNTIME_STATES:
        display_state = lifecycle_state
    elif requested_environment == "mainnet" and readiness_state is ReadinessState.BLOCKED:
        display_state = "MAINNET_BLOCKED"
    else:
        display_state = lifecycle_state

    return ReadinessReport(
        lifecycle_state=lifecycle_state,
        readiness_state=readiness_state,
        display_state=display_state,
        environment=requested_environment,
        blockers=tuple(blockers),
    )
