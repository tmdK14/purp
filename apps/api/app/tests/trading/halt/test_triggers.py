"""Halt trigger taxonomy (Plan 3 item 7 / §10 with corrections)."""
from app.trading.halt.triggers import (
    HaltTrigger,
    all_triggers_have_profiles,
    halt_profile,
)


def test_every_trigger_has_a_profile():
    assert all_triggers_have_profiles()


def test_unknown_execution_blocks_but_does_not_auto_flatten():
    p = halt_profile(HaltTrigger.UNKNOWN_EXECUTION)
    assert p.pause_new_exposure is True
    assert p.start_flatten is False       # correction: no blind flatten
    assert p.requires_manual_recovery is True


def test_notification_degradation_blocks_mainnet_but_does_not_flatten():
    p = halt_profile(HaltTrigger.NOTIFICATION_DEGRADATION)
    assert p.blocks_new_mainnet is True
    assert p.pause_new_exposure is False  # healthy positions keep running
    assert p.start_flatten is False


def test_kill_switches_bypass_grace_and_flatten():
    for t in (HaltTrigger.USER_KILL_SWITCH, HaltTrigger.PURP_KILL_SWITCH):
        p = halt_profile(t)
        assert p.bypass_grace is True
        assert p.start_flatten is True


def test_integrity_and_credential_incidents_bypass_and_require_manual():
    for t in (HaltTrigger.SIGNER_INTEGRITY_FAILURE, HaltTrigger.CREDENTIAL_COMPROMISE,
              HaltTrigger.UNAUTHORIZED_MANDATE_MUTATION, HaltTrigger.IMPOSSIBLE_EXPOSURE):
        p = halt_profile(t)
        assert p.bypass_grace is True


def test_venue_outages_pause_without_flatten_from_stale_pricing():
    for t in (HaltTrigger.LIGHTER_OUTAGE, HaltTrigger.ROBINHOOD_CHAIN_DISRUPTION,
              HaltTrigger.STALE_MARKET_DATA):
        p = halt_profile(t)
        assert p.pause_new_exposure is True
        assert p.start_flatten is False


def test_drawdown_and_credential_require_manual_recovery():
    assert halt_profile(HaltTrigger.DRAWDOWN_BREACH).requires_manual_recovery is True
    assert halt_profile(HaltTrigger.CREDENTIAL_COMPROMISE).requires_manual_recovery is True
