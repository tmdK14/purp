"""The total order over per-agent workflow kinds.

A live agent runs at most one workflow at a time (see
:mod:`app.trading.coordination.agent_lock`). When two workflows contend, this
ordering decides which wins: a strictly higher :class:`WorkflowPriority`
preempts a strictly lower one that currently holds the lock.

Emergency and revocation are the two authority-level priorities. They are
defined here now -- so the lock, the fencing tokens, and the preemption rule
are correct from the start -- even though their full workflows (an emergency
flatten, an authority revocation) only arrive in Plan 3. Defining them early
means a normal-strategy lease can already be *fenced* by a higher authority the
moment those workflows land, with no change to the coordination primitive.
"""
from __future__ import annotations

from enum import IntEnum


class WorkflowPriority(IntEnum):
    """Per-agent workflow priorities; a higher value preempts a lower one.

    The integer values are the ordering itself, so the preemption rule is a
    plain ``>`` comparison and the same values persist to the lock row's
    ``priority`` column.
    """

    FEE_COLLECTION = 1
    NORMAL_STRATEGY = 2
    RECONCILIATION = 3
    # Defined now; full workflows arrive in Plan 3.
    REVOCATION = 4
    EMERGENCY = 5


# A helper matching the plan's ``PREEMPTS = lambda a, b: a > b``: the new
# workflow preempts the held one iff it is strictly higher priority.
PREEMPTS = lambda new, held: int(new) > int(held)  # noqa: E731


def can_preempt(new: WorkflowPriority | int, held: WorkflowPriority | int) -> bool:
    """Return True iff ``new`` strictly outranks ``held`` and may preempt it.

    Equal priority never preempts: an already-running workflow of the same
    priority keeps the lock, which is what serializes same-kind workflows into
    one-at-a-time per agent.
    """
    return int(new) > int(held)
