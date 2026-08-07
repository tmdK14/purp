"""Plan 7 — production global emergency stop (domain)."""
from __future__ import annotations

import pytest

from app.trading.halt.production_emergency_stop import (
    EMERGENCY_TRIGGER,
    ProductionEmergencyStopError,
    assert_commands_allowed,
    emergency_halt_profile,
    evaluate_emergency_stop,
    sanitized_audit_event,
)


def test_inactive_when_flag_false():
    st = evaluate_emergency_stop(enabled=False, environment="mainnet")
    assert st.active is False
    assert st.blocks_new_commands is False
    assert st.blocks_autonomous_submit is False
    # reads always preserved
    assert st.preserves_market_ingestion is True
    assert st.preserves_reconciliation is True
    # no raise
    assert_commands_allowed(st)


def test_active_blocks_commands_but_preserves_reads():
    st = evaluate_emergency_stop(enabled=True, environment="mainnet")
    assert st.active is True
    assert st.source == "env_flag"
    assert st.blocks_new_commands is True
    assert st.blocks_autonomous_submit is True
    assert st.preserves_market_ingestion is True
    assert st.preserves_reconciliation is True
    with pytest.raises(ProductionEmergencyStopError):
        assert_commands_allowed(st)


def test_environment_isolation_is_carried():
    prod = evaluate_emergency_stop(enabled=True, environment="mainnet")
    stg = evaluate_emergency_stop(enabled=False, environment="testnet")
    assert prod.environment == "mainnet" and prod.active is True
    assert stg.environment == "testnet" and stg.active is False


def test_idempotent_evaluation():
    a = evaluate_emergency_stop(enabled=True, environment="mainnet")
    b = evaluate_emergency_stop(enabled=True, environment="mainnet")
    assert a == b  # frozen dataclass value-equality -> idempotent


def test_audit_event_is_sanitized():
    st = evaluate_emergency_stop(enabled=True, environment="mainnet")
    ev = sanitized_audit_event(st, actor="operator", action="activate")
    assert ev["kind"] == "production_emergency_stop"
    assert ev["action"] == "activate"
    assert ev["active"] is True
    assert ev["trigger"] == str(EMERGENCY_TRIGGER)
    # no secret-like keys
    blob = " ".join(f"{k}={v}" for k, v in ev.items()).lower()
    assert "token" not in blob and "secret" not in blob and "key" not in blob.replace("kind", "")


def test_maps_to_critical_kill_switch_profile():
    profile = emergency_halt_profile()
    assert profile.severity == "critical"
    assert profile.pause_new_exposure is True
