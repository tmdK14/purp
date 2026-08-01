"""Per-agent workflow serialization with fencing tokens and priority.

Two workers -- or a worker and a restart of itself -- must never run two
workflows against the same live agent at once: that is how an agent opens a
position twice or signs against a stale nonce. This package provides the
coordination primitive that serializes workflows *per live agent*:

* :mod:`app.trading.coordination.priority` -- the total order over workflow
  kinds. A higher-priority workflow (emergency, revocation) may preempt a lower
  one (normal strategy, fee collection) that is currently holding the lock.
* :mod:`app.trading.coordination.agent_lock` -- a fenced, priority-aware lease
  over :class:`~app.trading.models.coordination.AgentWorkflowLock`. Acquiring
  the lease always increments a monotonic ``fencing_token``; every side effect
  must ``validate`` its lease first, so a worker that lost the lock (to expiry
  or preemption) is fenced out and cannot write after the fact.

On PostgreSQL the lock row is taken ``FOR UPDATE`` so concurrent acquirers
serialize on the row; on SQLite (single writer, no ``FOR UPDATE``) the same
code path degrades to a plain read, and correctness still holds because the
fencing token -- not the row lock -- is what actually invalidates a stale
holder's writes.
"""
from __future__ import annotations

from .agent_lock import (
    FencedLease,
    LockUnavailable,
    StaleFencingToken,
    acquire,
    release,
    renew,
    validate,
)
from .priority import WorkflowPriority, can_preempt

__all__ = [
    "WorkflowPriority",
    "can_preempt",
    "FencedLease",
    "LockUnavailable",
    "StaleFencingToken",
    "acquire",
    "validate",
    "release",
    "renew",
]
