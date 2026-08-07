import pytest

from app.v1.domain import (
    AgentStatus,
    DepositStatus,
    DeploymentStatus,
    InvalidStateTransition,
    OrderStatus,
    TradeIntentStatus,
    VaultStatus,
    WithdrawalStatus,
    validate_transition,
)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (AgentStatus.DRAFT, AgentStatus.TESTING),
        # paper/shadow removed: testing advances straight to restricted_live.
        (AgentStatus.TESTING, AgentStatus.RESTRICTED_LIVE),
        (AgentStatus.RESTRICTED_LIVE, AgentStatus.PAUSED),
        (AgentStatus.PAUSED, AgentStatus.RESTRICTED_LIVE),
        (DeploymentStatus.PENDING, DeploymentStatus.STARTING),
        (DeploymentStatus.RUNNING, DeploymentStatus.PAUSED),
        (VaultStatus.DRAFT, VaultStatus.ACTIVE),
        (TradeIntentStatus.VALIDATING, TradeIntentStatus.APPROVED),
        (OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED),
        (DepositStatus.PROCESSING, DepositStatus.COMPLETED),
        (WithdrawalStatus.PENDING, WithdrawalStatus.CANCELLED),
    ],
)
def test_allowed_state_transitions(current, target):
    assert validate_transition(current, target) == target


def test_repeating_a_state_is_idempotent():
    assert validate_transition(VaultStatus.ACTIVE, VaultStatus.ACTIVE) == VaultStatus.ACTIVE


def test_agent_status_has_no_paper_or_shadow():
    members = {s.value for s in AgentStatus}
    assert "paper" not in members and "shadow" not in members
    assert members == {"draft", "testing", "restricted_live", "paused", "failed", "archived"}
    assert not hasattr(AgentStatus, "PAPER")
    assert not hasattr(AgentStatus, "SHADOW")


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (AgentStatus.ARCHIVED, AgentStatus.RESTRICTED_LIVE),
        # testing can no longer reach a (removed) paper/shadow state.
        (AgentStatus.TESTING, AgentStatus.PAUSED),
        (DeploymentStatus.STOPPED, DeploymentStatus.RUNNING),
        (VaultStatus.CLOSED, VaultStatus.ACTIVE),
        (TradeIntentStatus.REJECTED, TradeIntentStatus.APPROVED),
        (OrderStatus.FILLED, OrderStatus.SUBMITTED),
        (DepositStatus.COMPLETED, DepositStatus.PROCESSING),
        (WithdrawalStatus.COMPLETED, WithdrawalStatus.PENDING),
    ],
)
def test_invalid_state_transitions_are_rejected(current, target):
    with pytest.raises(InvalidStateTransition, match=f"{current.value} -> {target.value}"):
        validate_transition(current, target)
