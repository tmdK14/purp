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
        (AgentStatus.PAPER, AgentStatus.SHADOW),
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


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (AgentStatus.ARCHIVED, AgentStatus.PAPER),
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
