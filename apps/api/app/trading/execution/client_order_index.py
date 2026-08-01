"""Deterministic client_order_index allocation (Plan 2).

One allocation strategy, documented and enforced:

* **uint48**: the venue field is a uint48; allocated values are validated to
  ``0 < value <= 2^48-1``.
* **unique within the dedicated subaccount**: the value is one greater than the
  current maximum client_order_index recorded for that subaccount in the
  immutable ledger, so it collides with nothing already placed. The database
  ``(venue_account_index, client_order_index)`` unique constraint is the final
  backstop.
* **survives restarts**: it is derived from persisted ledger rows and then
  persisted on the intent — never held only in memory.
* **no hash randomization**: it is a monotonic counter, never derived from
  Python ``hash()`` or a set/dict iteration order.
* **never regenerated after UNKNOWN**: allocation happens exactly once, when the
  ``OrderIntent`` row is created. A retry reuses the persisted intent and its
  ``client_order_index``; this function is not called again for that intent.

Allocation must run under the per-agent workflow lock (Task 7) so two workers
cannot read the same maximum concurrently; the unique constraint turns any
residual race into a caught ``IntegrityError`` rather than a duplicate order.
"""
from __future__ import annotations

from sqlalchemy import func
from sqlmodel import Session, select

from app.trading.models.execution import OrderIntent

_UINT48_MAX = (1 << 48) - 1


class ClientOrderIndexExhausted(Exception):
    """The subaccount has consumed the entire uint48 client-order-index space."""


def allocate_client_order_index(session: Session, *, venue_account_index: int) -> int:
    """Return the next client_order_index for ``venue_account_index``.

    Deterministic monotonic successor of the subaccount's current maximum.
    Must be called under the per-agent lock; the caller persists it on the
    new ``OrderIntent`` in the same transaction.
    """
    current_max = session.exec(
        select(func.max(OrderIntent.client_order_index)).where(
            OrderIntent.venue_account_index == venue_account_index
        )
    ).one()
    nxt = int(current_max or 0) + 1
    if not (0 < nxt <= _UINT48_MAX):
        raise ClientOrderIndexExhausted(
            f"client_order_index space exhausted for subaccount {venue_account_index}"
        )
    return nxt
