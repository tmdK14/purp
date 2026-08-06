"""Plan 7 Phase 2 — normalized lifecycle mapping (deterministic, fail-closed)."""
from __future__ import annotations

import pytest

from app.trading.domain.lifecycle_mapping import (
    ACTIVE,
    ARCHIVED,
    AWAITING_ACCOUNT,
    AWAITING_FUNDING,
    AWAITING_REGISTRATION,
    BLOCKED,
    DRAFT,
    HALTED,
    PAUSED,
    READY,
    normalize_lifecycle,
)
from app.trading.domain.states import AgentState


# --- no LiveAgent: derive from marketplace status ----------------------------

@pytest.mark.parametrize("status,expected", [
    ("draft", DRAFT), ("profiling", DRAFT), ("routing", DRAFT), ("testing", DRAFT),
    ("ready", READY), ("live", ACTIVE), ("restricted_live", ACTIVE),
    ("paused", PAUSED), ("failed", BLOCKED), ("archived", ARCHIVED),
])
def test_status_only_mapping(status, expected):
    out = normalize_lifecycle(agent_status=status, live_state=None)
    assert out.lifecycle == expected
    assert out.execution_enabled is False


def test_unknown_status_is_blocked():
    out = normalize_lifecycle(agent_status="wat", live_state=None)
    assert out.lifecycle == BLOCKED
    assert out.blocker.startswith("unknown_agent_status")


# --- LiveAgent present: AgentState authoritative -----------------------------

@pytest.mark.parametrize("state,expected", [
    (AgentState.DRAFT, DRAFT),
    (AgentState.PROVISIONING, AWAITING_ACCOUNT),
    (AgentState.AWAITING_ACCOUNT, AWAITING_ACCOUNT),
    (AgentState.AWAITING_REGISTRATION, AWAITING_REGISTRATION),
    (AgentState.AWAITING_FUNDING, AWAITING_FUNDING),
    (AgentState.READY, READY),
    (AgentState.MAINNET_READY, READY),
    (AgentState.ACTIVE, ACTIVE),
    (AgentState.PAUSING, PAUSED),
    (AgentState.HALTED, HALTED),
    (AgentState.EMERGENCY_EXIT, HALTED),
    (AgentState.REVOKED, BLOCKED),
    (AgentState.ERROR, BLOCKED),
    (AgentState.ARCHIVED, ARCHIVED),
])
def test_state_mapping_covers_every_agent_state(state, expected):
    out = normalize_lifecycle(agent_status="live", live_state=state.value)
    assert out.lifecycle == expected


def test_every_agent_state_is_mapped():
    # No AgentState may be unmapped (would KeyError -> silent gap).
    for state in AgentState:
        out = normalize_lifecycle(agent_status="draft", live_state=state.value)
        assert out.lifecycle in {
            DRAFT, AWAITING_ACCOUNT, AWAITING_REGISTRATION, AWAITING_FUNDING,
            READY, ACTIVE, PAUSED, HALTED, ARCHIVED, BLOCKED,
        }


def test_unknown_execution_state_is_blocked():
    out = normalize_lifecycle(agent_status="live", live_state="NONSENSE")
    assert out.lifecycle == BLOCKED
    assert out.blocker.startswith("unknown_execution_state")


# --- impossible combinations fail closed -------------------------------------

def test_archived_record_with_active_state_is_blocked():
    out = normalize_lifecycle(agent_status="archived", live_state=AgentState.ACTIVE.value)
    assert out.lifecycle == BLOCKED
    assert out.blocker == "archived_record_with_live_state"


# --- execution stays disabled ------------------------------------------------

def test_active_execution_disabled_unless_submission_enabled():
    off = normalize_lifecycle(agent_status="live", live_state=AgentState.ACTIVE.value)
    assert off.execution_enabled is False
    on = normalize_lifecycle(
        agent_status="live", live_state=AgentState.ACTIVE.value, submission_enabled=True
    )
    assert on.execution_enabled is True


def test_awaiting_api_key_derived_from_discovery():
    from app.trading.domain.lifecycle_mapping import AWAITING_API_KEY, AWAITING_REGISTRATION
    from app.trading.domain.states import AgentState
    # account exists, registration-waiting, but no api-key slot -> AWAITING_API_KEY
    out = normalize_lifecycle(
        agent_status="draft", live_state=AgentState.AWAITING_REGISTRATION.value,
        has_api_key=False,
    )
    assert out.lifecycle == AWAITING_API_KEY
    # with an api-key present -> stays AWAITING_REGISTRATION
    out2 = normalize_lifecycle(
        agent_status="draft", live_state=AgentState.AWAITING_REGISTRATION.value,
        has_api_key=True,
    )
    assert out2.lifecycle == AWAITING_REGISTRATION
