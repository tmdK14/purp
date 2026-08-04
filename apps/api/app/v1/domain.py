"""Canonical V1 terminology and application-enforced state transitions."""
from __future__ import annotations

from enum import StrEnum
from typing import TypeVar


class AgentStatus(StrEnum):
    DRAFT = "draft"
    TESTING = "testing"
    PAPER = "paper"
    SHADOW = "shadow"
    RESTRICTED_LIVE = "restricted_live"
    PAUSED = "paused"
    FAILED = "failed"
    ARCHIVED = "archived"


class DeploymentMode(StrEnum):
    # Live-testnet is the only accepted deployment mode. Paper and shadow were
    # removed from the accepted vocabulary (v1_vault_live_mode).
    RESTRICTED_LIVE = "restricted_live"


class DeploymentStatus(StrEnum):
    PENDING = "pending"
    STARTING = "starting"
    RUNNING = "running"
    DEGRADED = "degraded"
    DISCONNECTED = "disconnected"
    PAUSED = "paused"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


class VaultStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    CLOSING = "closing"
    CLOSED = "closed"


class TradeIntentStatus(StrEnum):
    RECEIVED = "received"
    VALIDATING = "validating"
    APPROVED = "approved"
    REJECTED = "rejected"
    ORDERED = "ordered"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class OrderStatus(StrEnum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    FAILED = "failed"


class DepositStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WithdrawalStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class InvalidStateTransition(ValueError):
    """Raised when a domain object is asked to make an undeclared transition."""


_TRANSITIONS: dict[StrEnum, frozenset[StrEnum]] = {
    AgentStatus.DRAFT: frozenset({AgentStatus.TESTING, AgentStatus.ARCHIVED}),
    AgentStatus.TESTING: frozenset({AgentStatus.DRAFT, AgentStatus.PAPER, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
    AgentStatus.PAPER: frozenset({AgentStatus.SHADOW, AgentStatus.PAUSED, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
    AgentStatus.SHADOW: frozenset({AgentStatus.PAPER, AgentStatus.RESTRICTED_LIVE, AgentStatus.PAUSED, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
    AgentStatus.RESTRICTED_LIVE: frozenset({AgentStatus.PAUSED, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
    AgentStatus.PAUSED: frozenset({AgentStatus.TESTING, AgentStatus.PAPER, AgentStatus.SHADOW, AgentStatus.RESTRICTED_LIVE, AgentStatus.ARCHIVED}),
    AgentStatus.FAILED: frozenset({AgentStatus.TESTING, AgentStatus.PAUSED, AgentStatus.ARCHIVED}),
    AgentStatus.ARCHIVED: frozenset(),
    DeploymentStatus.PENDING: frozenset({DeploymentStatus.STARTING, DeploymentStatus.RUNNING, DeploymentStatus.STOPPED, DeploymentStatus.FAILED}),
    DeploymentStatus.STARTING: frozenset({DeploymentStatus.RUNNING, DeploymentStatus.DEGRADED, DeploymentStatus.DISCONNECTED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
    DeploymentStatus.RUNNING: frozenset({DeploymentStatus.DEGRADED, DeploymentStatus.DISCONNECTED, DeploymentStatus.PAUSED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
    DeploymentStatus.DEGRADED: frozenset({DeploymentStatus.RUNNING, DeploymentStatus.DISCONNECTED, DeploymentStatus.PAUSED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
    DeploymentStatus.DISCONNECTED: frozenset({DeploymentStatus.STARTING, DeploymentStatus.RUNNING, DeploymentStatus.PAUSED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
    DeploymentStatus.PAUSED: frozenset({DeploymentStatus.STARTING, DeploymentStatus.RUNNING, DeploymentStatus.STOPPING, DeploymentStatus.STOPPED, DeploymentStatus.FAILED}),
    DeploymentStatus.STOPPING: frozenset({DeploymentStatus.STOPPED, DeploymentStatus.FAILED}),
    DeploymentStatus.STOPPED: frozenset(),
    DeploymentStatus.FAILED: frozenset(),
    VaultStatus.DRAFT: frozenset({VaultStatus.ACTIVE, VaultStatus.PAUSED, VaultStatus.CLOSED}),
    VaultStatus.ACTIVE: frozenset({VaultStatus.PAUSED, VaultStatus.CLOSING}),
    VaultStatus.PAUSED: frozenset({VaultStatus.ACTIVE, VaultStatus.CLOSING}),
    VaultStatus.CLOSING: frozenset({VaultStatus.CLOSED}),
    VaultStatus.CLOSED: frozenset(),
    TradeIntentStatus.RECEIVED: frozenset({TradeIntentStatus.VALIDATING, TradeIntentStatus.REJECTED, TradeIntentStatus.CANCELLED}),
    TradeIntentStatus.VALIDATING: frozenset({TradeIntentStatus.APPROVED, TradeIntentStatus.REJECTED, TradeIntentStatus.FAILED}),
    TradeIntentStatus.APPROVED: frozenset({TradeIntentStatus.ORDERED, TradeIntentStatus.CANCELLED, TradeIntentStatus.FAILED}),
    TradeIntentStatus.ORDERED: frozenset({TradeIntentStatus.COMPLETED, TradeIntentStatus.CANCELLED, TradeIntentStatus.FAILED}),
    TradeIntentStatus.REJECTED: frozenset(),
    TradeIntentStatus.COMPLETED: frozenset(),
    TradeIntentStatus.CANCELLED: frozenset(),
    TradeIntentStatus.FAILED: frozenset(),
    OrderStatus.PENDING: frozenset({OrderStatus.SUBMITTED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.FAILED}),
    OrderStatus.SUBMITTED: frozenset({OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.FAILED}),
    OrderStatus.PARTIALLY_FILLED: frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.FAILED}),
    OrderStatus.FILLED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
    OrderStatus.FAILED: frozenset(),
    DepositStatus.PENDING: frozenset({DepositStatus.PROCESSING, DepositStatus.CANCELLED, DepositStatus.FAILED}),
    DepositStatus.PROCESSING: frozenset({DepositStatus.COMPLETED, DepositStatus.CANCELLED, DepositStatus.FAILED}),
    DepositStatus.COMPLETED: frozenset(),
    DepositStatus.CANCELLED: frozenset(),
    DepositStatus.FAILED: frozenset(),
    WithdrawalStatus.PENDING: frozenset({WithdrawalStatus.PROCESSING, WithdrawalStatus.CANCELLED, WithdrawalStatus.FAILED}),
    WithdrawalStatus.PROCESSING: frozenset({WithdrawalStatus.COMPLETED, WithdrawalStatus.CANCELLED, WithdrawalStatus.FAILED}),
    WithdrawalStatus.COMPLETED: frozenset(),
    WithdrawalStatus.CANCELLED: frozenset(),
    WithdrawalStatus.FAILED: frozenset(),
}

# StrEnum members compare like their string values, so statuses such as
# AgentStatus.PAUSED and DeploymentStatus.PAUSED collide as plain dict keys.
# Keep the two domains with overlapping-but-different transition graphs keyed by
# their concrete enum type; the generic map remains valid for the other graphs.
_TYPED_TRANSITIONS: dict[type[StrEnum], dict[StrEnum, frozenset[StrEnum]]] = {
    AgentStatus: {
        AgentStatus.DRAFT: frozenset({AgentStatus.TESTING, AgentStatus.ARCHIVED}),
        AgentStatus.TESTING: frozenset({AgentStatus.DRAFT, AgentStatus.PAPER, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
        AgentStatus.PAPER: frozenset({AgentStatus.SHADOW, AgentStatus.PAUSED, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
        AgentStatus.SHADOW: frozenset({AgentStatus.PAPER, AgentStatus.RESTRICTED_LIVE, AgentStatus.PAUSED, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
        AgentStatus.RESTRICTED_LIVE: frozenset({AgentStatus.PAUSED, AgentStatus.FAILED, AgentStatus.ARCHIVED}),
        AgentStatus.PAUSED: frozenset({AgentStatus.TESTING, AgentStatus.PAPER, AgentStatus.SHADOW, AgentStatus.RESTRICTED_LIVE, AgentStatus.ARCHIVED}),
        AgentStatus.FAILED: frozenset({AgentStatus.TESTING, AgentStatus.PAUSED, AgentStatus.ARCHIVED}),
        AgentStatus.ARCHIVED: frozenset(),
    },
    DeploymentStatus: {
        DeploymentStatus.PENDING: frozenset({DeploymentStatus.STARTING, DeploymentStatus.RUNNING, DeploymentStatus.STOPPED, DeploymentStatus.FAILED}),
        DeploymentStatus.STARTING: frozenset({DeploymentStatus.RUNNING, DeploymentStatus.DEGRADED, DeploymentStatus.DISCONNECTED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
        DeploymentStatus.RUNNING: frozenset({DeploymentStatus.DEGRADED, DeploymentStatus.DISCONNECTED, DeploymentStatus.PAUSED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
        DeploymentStatus.DEGRADED: frozenset({DeploymentStatus.RUNNING, DeploymentStatus.DISCONNECTED, DeploymentStatus.PAUSED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
        DeploymentStatus.DISCONNECTED: frozenset({DeploymentStatus.STARTING, DeploymentStatus.RUNNING, DeploymentStatus.PAUSED, DeploymentStatus.STOPPING, DeploymentStatus.FAILED}),
        DeploymentStatus.PAUSED: frozenset({DeploymentStatus.STARTING, DeploymentStatus.RUNNING, DeploymentStatus.STOPPING, DeploymentStatus.STOPPED, DeploymentStatus.FAILED}),
        DeploymentStatus.STOPPING: frozenset({DeploymentStatus.STOPPED, DeploymentStatus.FAILED}),
        DeploymentStatus.STOPPED: frozenset(),
        DeploymentStatus.FAILED: frozenset(),
    },
    VaultStatus: {
        VaultStatus.DRAFT: frozenset({VaultStatus.ACTIVE, VaultStatus.PAUSED, VaultStatus.CLOSED}),
        VaultStatus.ACTIVE: frozenset({VaultStatus.PAUSED, VaultStatus.CLOSING}),
        VaultStatus.PAUSED: frozenset({VaultStatus.ACTIVE, VaultStatus.CLOSING}),
        VaultStatus.CLOSING: frozenset({VaultStatus.CLOSED}),
        VaultStatus.CLOSED: frozenset(),
    },
    TradeIntentStatus: {
        TradeIntentStatus.RECEIVED: frozenset({TradeIntentStatus.VALIDATING, TradeIntentStatus.REJECTED, TradeIntentStatus.CANCELLED}),
        TradeIntentStatus.VALIDATING: frozenset({TradeIntentStatus.APPROVED, TradeIntentStatus.REJECTED, TradeIntentStatus.FAILED}),
        TradeIntentStatus.APPROVED: frozenset({TradeIntentStatus.ORDERED, TradeIntentStatus.CANCELLED, TradeIntentStatus.FAILED}),
        TradeIntentStatus.ORDERED: frozenset({TradeIntentStatus.COMPLETED, TradeIntentStatus.CANCELLED, TradeIntentStatus.FAILED}),
        TradeIntentStatus.REJECTED: frozenset(),
        TradeIntentStatus.COMPLETED: frozenset(),
        TradeIntentStatus.CANCELLED: frozenset(),
        TradeIntentStatus.FAILED: frozenset(),
    },
    OrderStatus: {
        OrderStatus.PENDING: frozenset({OrderStatus.SUBMITTED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.FAILED}),
        OrderStatus.SUBMITTED: frozenset({OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.FAILED}),
        OrderStatus.PARTIALLY_FILLED: frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.FAILED}),
        OrderStatus.FILLED: frozenset(),
        OrderStatus.CANCELLED: frozenset(),
        OrderStatus.REJECTED: frozenset(),
        OrderStatus.FAILED: frozenset(),
    },
    DepositStatus: {
        DepositStatus.PENDING: frozenset({DepositStatus.PROCESSING, DepositStatus.CANCELLED, DepositStatus.FAILED}),
        DepositStatus.PROCESSING: frozenset({DepositStatus.COMPLETED, DepositStatus.CANCELLED, DepositStatus.FAILED}),
        DepositStatus.COMPLETED: frozenset(),
        DepositStatus.CANCELLED: frozenset(),
        DepositStatus.FAILED: frozenset(),
    },
    WithdrawalStatus: {
        WithdrawalStatus.PENDING: frozenset({WithdrawalStatus.PROCESSING, WithdrawalStatus.CANCELLED, WithdrawalStatus.FAILED}),
        WithdrawalStatus.PROCESSING: frozenset({WithdrawalStatus.COMPLETED, WithdrawalStatus.CANCELLED, WithdrawalStatus.FAILED}),
        WithdrawalStatus.COMPLETED: frozenset(),
        WithdrawalStatus.CANCELLED: frozenset(),
        WithdrawalStatus.FAILED: frozenset(),
    },
}

State = TypeVar("State", bound=StrEnum)


def validate_transition(current: State, target: State) -> State:
    """Return the target for allowed/idempotent changes; reject every other edge."""
    if type(current) is not type(target):
        raise InvalidStateTransition(
            f"state domains differ: {type(current).__name__} -> {type(target).__name__}"
        )
    domain_transitions = _TYPED_TRANSITIONS.get(type(current), _TRANSITIONS)
    if current == target or target in domain_transitions.get(current, frozenset()):
        return target
    raise InvalidStateTransition(f"invalid transition: {current.value} -> {target.value}")
