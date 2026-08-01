"""Plan 5 readiness aggregator: three states + per-blocker + MAINNET_BLOCKED."""
from __future__ import annotations

from datetime import datetime, timezone

from app.v1.live.readiness import (
    MAINNET_GATE_CODES,
    BlockerStatus,
    GateEvidence,
    ReadinessState,
    aggregate_readiness,
)

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)
ALL_GATES = frozenset(code for code, _, _ in MAINNET_GATE_CODES)
# Every gate SATISFIED with an executed-evidence ref (external gates REQUIRE one).
ALL_EVIDENCE = {
    code: GateEvidence(BlockerStatus.SATISFIED, evidence_ref=f"ev:{code}", last_checked=NOW)
    for code, _, _ in MAINNET_GATE_CODES
}


def test_fail_closed_when_no_gates_satisfied():
    r = aggregate_readiness(
        lifecycle_state="TESTNET_READY", requested_environment="mainnet",
        satisfied_gates=frozenset(), now=NOW,
    )
    assert r.readiness_state is ReadinessState.BLOCKED
    assert r.display_state == "MAINNET_BLOCKED"
    assert len(r.unmet) == len(MAINNET_GATE_CODES)
    # every blocker exposes the required fields
    b = r.blockers[0]
    assert b.code and b.status is BlockerStatus.BLOCKED and b.last_checked == NOW


def test_all_gates_satisfied_with_evidence_is_ready():
    r = aggregate_readiness(
        lifecycle_state="TESTNET_READY", requested_environment="mainnet",
        gate_evidence=ALL_EVIDENCE, now=NOW,
    )
    assert r.readiness_state is ReadinessState.READY
    assert r.display_state == "TESTNET_READY"  # not mainnet-blocked
    assert r.unmet == ()
    assert r.snapshot_version  # immutable readiness result activation can bind to


def test_external_gate_in_satisfied_set_without_evidence_stays_blocked():
    # Mere set membership can never satisfy an external BLOCKED_REQUIRED gate.
    r = aggregate_readiness(
        lifecycle_state="TESTNET_READY", requested_environment="mainnet",
        satisfied_gates=ALL_GATES, now=NOW,  # no evidence refs
    )
    assert r.readiness_state is ReadinessState.BLOCKED
    ext = [b for b in r.blockers if b.externally_verifiable]
    assert all(b.status is BlockerStatus.BLOCKED for b in ext)


def test_user_gate_without_evidence_is_pending_not_blocked():
    r = aggregate_readiness(
        lifecycle_state="DRAFT", requested_environment="mainnet",
        satisfied_gates=frozenset(), now=NOW,
    )
    email = [b for b in r.blockers if b.code == "EMAIL_VERIFIED"][0]
    assert email.status is BlockerStatus.PENDING and email.user_action_available is True


def test_snapshot_version_changes_with_evidence():
    a = aggregate_readiness(lifecycle_state="DRAFT", requested_environment="mainnet",
                            satisfied_gates=frozenset(), now=NOW).snapshot_version
    b = aggregate_readiness(lifecycle_state="DRAFT", requested_environment="mainnet",
                            gate_evidence=ALL_EVIDENCE, now=NOW).snapshot_version
    assert a and b and a != b  # different evidence -> different immutable snapshot


def test_external_gates_are_flagged_blocked_required_and_not_user_actionable():
    r = aggregate_readiness(
        lifecycle_state="TESTNET_READY", requested_environment="mainnet",
        satisfied_gates=frozenset(), now=NOW,
    )
    ext = {b.code for b in r.blockers if b.externally_verifiable}
    assert "GCP_SIGNER_DEPLOYMENT" in ext and "SIGNING_DOMAIN_VERIFICATION" in ext
    for b in r.blockers:
        if b.externally_verifiable:
            assert b.blocked_required is True
            assert b.user_action_available is False  # never locally satisfiable


def test_user_actionable_gates_offer_action():
    r = aggregate_readiness(
        lifecycle_state="DRAFT", requested_environment="mainnet",
        satisfied_gates=frozenset(), now=NOW,
    )
    email = [b for b in r.blockers if b.code == "EMAIL_VERIFIED"][0]
    assert email.user_action_available is True and email.blocked_required is False


def test_runtime_state_passes_through_display():
    r = aggregate_readiness(
        lifecycle_state="ACTIVE", requested_environment="mainnet",
        satisfied_gates=frozenset(), now=NOW,
    )
    assert r.display_state == "ACTIVE"  # runtime state is not overridden by readiness


def test_testnet_request_not_labeled_mainnet_blocked():
    r = aggregate_readiness(
        lifecycle_state="DRAFT", requested_environment="testnet",
        satisfied_gates=frozenset(), now=NOW,
    )
    assert r.display_state == "DRAFT"
