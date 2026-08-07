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
from hashlib import sha256
from typing import Optional


class BlockerStatus(StrEnum):
    SATISFIED = "SATISFIED"
    BLOCKED = "BLOCKED"
    PENDING = "PENDING"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass(frozen=True, slots=True)
class GateEvidence:
    """Authoritative evidence for one gate, from real records."""

    status: BlockerStatus
    evidence_ref: Optional[str] = None
    last_checked: Optional[datetime] = None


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
    snapshot_version: str = ""

    @property
    def unmet(self) -> tuple[Blocker, ...]:
        return tuple(b for b in self.blockers if b.status is not BlockerStatus.SATISFIED)


def _snapshot_version(environment: str, blockers: tuple[Blocker, ...]) -> str:
    """Immutable hash of the readiness result so activation binds to it exactly."""
    h = sha256()
    h.update(environment.encode())
    for b in sorted(blockers, key=lambda x: x.code):
        h.update(f"|{b.code}:{b.status}:{b.evidence_ref or ''}".encode())
    return h.hexdigest()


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
    satisfied_gates: Optional[frozenset[str]] = None,
    gate_evidence: Optional[dict[str, GateEvidence]] = None,
    evidence: Optional[dict[str, str]] = None,
    now: Optional[datetime] = None,
) -> ReadinessReport:
    """Build the authoritative readiness report from real evidence records.

    Provide ``gate_evidence`` (per-gate status + evidence ref, the authoritative
    form) and/or the simpler ``satisfied_gates`` set. A gate is SATISFIED only
    when current evidence exists; a user-actionable gate with no evidence is
    PENDING; an external / BLOCKED_REQUIRED gate with no executed evidence record
    stays BLOCKED. No config/frontend flag can synthesize evidence — only records
    passed here (built from the DB) can move a gate to SATISFIED, and external
    gates require an executed-evidence record.
    """
    evidence = evidence or {}
    gate_evidence = gate_evidence or {}
    satisfied_gates = satisfied_gates or frozenset()
    blockers: list[Blocker] = []
    for code, ext, req in MAINNET_GATE_CODES:
        ev = gate_evidence.get(code)
        if ev is not None:
            status = ev.status
            evidence_ref = ev.evidence_ref
            last_checked = ev.last_checked or now
        elif code in satisfied_gates:
            status = BlockerStatus.SATISFIED
            evidence_ref = evidence.get(code)
            last_checked = now
        else:
            # No evidence: external/BLOCKED_REQUIRED -> BLOCKED; user gate -> PENDING.
            status = BlockerStatus.BLOCKED if ext else BlockerStatus.PENDING
            evidence_ref = evidence.get(code)
            last_checked = now
        # An external gate can never be SATISFIED without an executed-evidence ref.
        if ext and status is BlockerStatus.SATISFIED and not evidence_ref:
            status = BlockerStatus.BLOCKED
        blockers.append(
            Blocker(
                code=code, status=status, evidence_ref=evidence_ref, last_checked=last_checked,
                externally_verifiable=ext, blocked_required=req,
                user_action_available=(not ext) and status is not BlockerStatus.SATISFIED,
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

    blockers_t = tuple(blockers)
    return ReadinessReport(
        lifecycle_state=lifecycle_state,
        readiness_state=readiness_state,
        display_state=display_state,
        environment=requested_environment,
        blockers=blockers_t,
        snapshot_version=_snapshot_version(requested_environment, blockers_t),
    )
