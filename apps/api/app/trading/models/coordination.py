"""The per-agent workflow lock: mutable operational coordination state.

:class:`AgentWorkflowLock` is a single row per live agent that serializes
workflows against that agent. Unlike the execution ledger, it is *not* an
append-only record: its holder, priority, lease window, and ``active`` flag are
meant to change on every acquire/release, and the same row is reused for the
agent's entire life. It is therefore deliberately *not* registered with the
immutability guard (:mod:`app.trading.models.immutability`).

The one field that only ever moves in one direction is ``fencing_token``: every
successful acquire increments it and nothing ever decrements or resets it. That
monotonic counter is what fences a worker that lost the lock -- a holder whose
token no longer matches the row can no longer validate its lease, so it cannot
apply a write after being preempted or timed out. See
:mod:`app.trading.coordination.agent_lock`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Index
from sqlmodel import Field, SQLModel

from app.v1.models import utcnow


class AgentWorkflowLock(SQLModel, table=True):
    """One lock row per live agent, serializing its workflows.

    ``fencing_token`` is monotonic: it increments on every successful acquire
    (including a preemption) and is never decremented or reset, so a stale
    holder is detectable forever. ``holder`` is an opaque worker/workflow id;
    ``priority`` is the :class:`~app.trading.coordination.priority.WorkflowPriority`
    value of the current holder. ``active`` plus the ``expires_at`` lease window
    together decide whether a new acquirer may take the lock.
    """

    __tablename__ = "live_agent_workflow_locks"
    __table_args__ = (
        # One lock row per agent: the acquire path relies on this to upsert a
        # single row and take it FOR UPDATE.
        Index(
            "uq_agent_lock_live_agent",
            "live_agent_id",
            unique=True,
        ),
        CheckConstraint("priority >= 0", name="ck_agent_lock_priority"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    live_agent_id: int = Field(foreign_key="live_agents.id")
    fencing_token: int = 0
    holder: str = ""
    priority: int = 0
    acquired_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    active: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
