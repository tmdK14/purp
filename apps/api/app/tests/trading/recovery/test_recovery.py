"""Recovery service — 5-minute stability + manual-only incidents (Plan 3 item 8)."""
import pytest

from app.trading.recovery.service import RecoveryDecision, RecoveryGates, RecoveryService


def _gates(**over) -> RecoveryGates:
    base = dict(
        positions_flat=True, no_open_orders=True, no_unknown_orders=True,
        reconciliation_clean=True, signer_healthy=True,
        emergency_controller_healthy=True, order_book_fresh=True, venue_stable=True,
        strategy_version_unchanged=True, mandate_version_unchanged=True,
        effective_version_unchanged=True, eligible=True, email_ready=True, push_ready=True,
    )
    base.update(over)
    return RecoveryGates(**base)


def test_automatic_resume_after_five_healthy_minutes():
    svc = RecoveryService()
    svc.observe("a", _gates(), now=0.0)
    assert svc.evaluate("a", now=299.0).can_resume is False
    svc.observe("a", _gates(), now=300.0)
    assert svc.evaluate("a", now=300.0).can_resume is True


def test_failure_resets_the_timer():
    svc = RecoveryService()
    svc.observe("a", _gates(), now=0.0)
    svc.observe("a", _gates(), now=240.0)         # 4 min healthy
    svc.observe("a", _gates(order_book_fresh=False), now=240.0)  # a failure
    svc.observe("a", _gates(), now=241.0)         # healthy again -> restart
    # 4 more minutes is NOT enough because the window restarted at 241.
    assert svc.evaluate("a", now=481.0).can_resume is False
    assert svc.evaluate("a", now=541.0).can_resume is True  # 300s after restart


@pytest.mark.parametrize("failing", [
    "positions_flat", "no_open_orders", "no_unknown_orders", "reconciliation_clean",
    "signer_healthy", "emergency_controller_healthy", "order_book_fresh",
    "venue_stable", "strategy_version_unchanged", "mandate_version_unchanged",
    "effective_version_unchanged", "eligible", "email_ready", "push_ready",
])
def test_any_failed_gate_prevents_auto_resume(failing):
    svc = RecoveryService()
    svc.observe("a", _gates(**{failing: False}), now=0.0)
    svc.observe("a", _gates(**{failing: False}), now=400.0)
    assert svc.evaluate("a", now=400.0).can_resume is False


@pytest.mark.parametrize("incident", ["security", "credential", "integrity", "compliance"])
def test_security_class_incidents_require_manual(incident):
    svc = RecoveryService()
    svc.observe("a", _gates(), now=0.0)
    d = svc.evaluate("a", now=1000.0, incident_class=incident)
    assert d.can_resume is False
    assert d.mode == "manual"


def test_plan4_readiness_defaults_fail_closed():
    # With eligibility/email/push not ready, no automatic resume ever.
    svc = RecoveryService()
    svc.observe("a", _gates(eligible=False, email_ready=False, push_ready=False), now=0.0)
    svc.observe("a", _gates(eligible=False, email_ready=False, push_ready=False), now=1000.0)
    assert svc.evaluate("a", now=1000.0).can_resume is False


def test_manual_resume_allowed_only_when_healthy():
    svc = RecoveryService()
    svc.observe("a", _gates(), now=0.0)
    assert svc.evaluate("a", now=1.0, mode="manual").can_resume is True
    svc.observe("a", _gates(signer_healthy=False), now=2.0)
    assert svc.evaluate("a", now=3.0, mode="manual").can_resume is False


def test_observations_must_be_monotonic():
    svc = RecoveryService()
    svc.observe("a", _gates(), now=10.0)
    with pytest.raises(ValueError):
        svc.observe("a", _gates(), now=5.0)
