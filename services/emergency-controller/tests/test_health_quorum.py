"""45-second fail-closed health-quorum state machine (Plan 3 Task 7 / §12).

Explicit states: HEALTHY -> SUSPECTED_FAILURE -> GRACE_ACTIVE -> FAIL_CLOSED
-> RECOVERING -> HEALTHY. Requires two genuinely independent failed paths,
continuous 45s failure, monotonic timing, timer reset when health returns, a
critical-trigger bypass, and no flatten merely because monitoring is down.
"""
from __future__ import annotations

from app.health_quorum import HealthQuorum, QuorumState


def _q() -> HealthQuorum:
    # 'venue' and 'orderbook' share a provider group -> NOT independent.
    return HealthQuorum(
        grace_seconds=45,
        path_groups={"signer": "signer", "venue": "lighter", "orderbook": "lighter", "auth": "purp"},
    )


def test_starts_healthy():
    assert _q().state is QuorumState.HEALTHY


def test_one_failed_path_is_suspected_not_grace():
    q = _q()
    q.observe(path="signer", healthy=False, now=0.0)
    assert q.state is QuorumState.SUSPECTED_FAILURE
    assert q.should_fail_closed() is False


def test_two_independent_failures_start_grace_then_fail_at_45s():
    q = _q()
    q.observe(path="signer", healthy=False, now=0.0)
    q.observe(path="auth", healthy=False, now=0.0)  # independent group
    assert q.state is QuorumState.GRACE_ACTIVE
    q.observe(path="signer", healthy=False, now=44.0)
    assert q.state is QuorumState.GRACE_ACTIVE
    assert q.should_fail_closed() is False
    q.observe(path="signer", healthy=False, now=45.0)
    assert q.state is QuorumState.FAIL_CLOSED
    assert q.should_fail_closed() is True


def test_same_provider_failures_are_not_independent():
    q = _q()
    # venue + orderbook both derive from the 'lighter' provider -> counts as one.
    q.observe(path="venue", healthy=False, now=0.0)
    q.observe(path="orderbook", healthy=False, now=0.0)
    assert q.state is QuorumState.SUSPECTED_FAILURE  # not GRACE
    q.observe(path="venue", healthy=False, now=100.0)
    assert q.should_fail_closed() is False


def test_health_return_resets_the_timer():
    q = _q()
    q.observe(path="signer", healthy=False, now=0.0)
    q.observe(path="auth", healthy=False, now=0.0)
    assert q.state is QuorumState.GRACE_ACTIVE
    q.observe(path="auth", healthy=True, now=10.0)  # one path recovers
    assert q.state in (QuorumState.SUSPECTED_FAILURE, QuorumState.RECOVERING)
    assert q.should_fail_closed() is False
    # A later second failure must start a NEW 45s window, not resume the old one.
    q.observe(path="auth", healthy=False, now=20.0)
    q.observe(path="signer", healthy=False, now=20.0)
    q.observe(path="signer", healthy=False, now=60.0)  # 40s since restart
    assert q.should_fail_closed() is False


def test_critical_trigger_bypasses_grace():
    q = _q()
    q.critical("SIGNER_POLICY_INTEGRITY_FAILURE", now=0.0)
    assert q.state is QuorumState.FAIL_CLOSED
    assert q.should_fail_closed() is True


def test_monitoring_outage_alone_does_not_flatten():
    q = _q()
    # A single monitoring/health source being unavailable is one path only.
    q.observe(path="auth", healthy=False, now=0.0)
    q.observe(path="auth", healthy=False, now=100.0)
    assert q.should_fail_closed() is False


def test_recovery_requires_all_paths_healthy():
    q = _q()
    q.observe(path="signer", healthy=False, now=0.0)
    q.observe(path="auth", healthy=False, now=0.0)
    q.observe(path="signer", healthy=False, now=45.0)
    assert q.state is QuorumState.FAIL_CLOSED
    q.observe(path="signer", healthy=True, now=50.0)
    assert q.state in (QuorumState.RECOVERING, QuorumState.FAIL_CLOSED)
    q.observe(path="auth", healthy=True, now=51.0)
    assert q.state is QuorumState.HEALTHY
    assert q.should_fail_closed() is False


def test_observations_require_monotonic_time():
    q = _q()
    q.observe(path="signer", healthy=False, now=10.0)
    import pytest
    with pytest.raises(ValueError):
        q.observe(path="signer", healthy=False, now=5.0)  # goes backwards
