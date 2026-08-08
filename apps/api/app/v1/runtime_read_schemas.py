"""Response schemas for the runtime read surface (Plan 7): activity + reconciliation.

Read-only projections that let an external agent runtime observe the outcome of
its own work (decisions -> proposals -> risk -> reconciliation) without any
owner/wallet privileges. Every field is a safe projection; no raw idempotency
key, secret, or another agent's data is ever exposed.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RuntimeActivityItem(_Out):
    """One entry in the agent's own activity feed.

    ``kind`` is one of ``decision`` / ``proposal`` / ``risk`` / ``reconciliation``.
    ``status`` carries the entry's salient state (a decision_type, a proposal
    lifecycle state, a risk verdict, or a reconciliation health). ``reference_id``
    is the durable business id of the referenced resource.
    """

    id: str
    kind: str
    timestamp: datetime
    reference_id: Optional[str] = None
    status: Optional[str] = None
    note: Optional[str] = None


class RuntimeActivityOut(_Out):
    generated_at: datetime
    items: list[RuntimeActivityItem]
    limit: int


class RuntimeReconciliationOut(_Out):
    """The reconciliation health for the agent's own live account. Read-only: the
    runtime observes reconciliation but never controls it."""

    health: Optional[str] = None
    last_reconciliation_at: Optional[datetime] = None
    orders_checked: int = 0
    mismatches_count: int = 0
    unknown_count: int = 0
    worker_status: Optional[str] = None
    worker_last_beat_at: Optional[datetime] = None
    worker_heartbeat_age_seconds: Optional[float] = None


__all__ = [
    "RuntimeActivityItem",
    "RuntimeActivityOut",
    "RuntimeReconciliationOut",
]
