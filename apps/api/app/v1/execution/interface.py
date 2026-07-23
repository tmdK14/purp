"""The execution seam: one interface, two simulated adapters, no live branch.

Everything upstream of this module -- intents, risk, orchestration -- decides
*whether* a trade may happen. Everything below it decides *how* it is filled.
Keeping the two apart is what makes the "no real order" guarantee checkable in
one place instead of being an emergent property of the whole runtime.

Three rules hold the guarantee up, and all three are enforced here rather than
by convention:

- ``adapter_for`` is an **allowlist**. ``paper`` and ``shadow`` each name a
  class; every other mode -- including ``restricted_live``, which the vault
  schema does permit -- raises ``EXECUTION_DISABLED``. A mode that is not
  understood must never fall through to a default adapter.
- There is no live adapter to return. The package holds no symbol for one and
  the release gate in the suite asserts that it still does not.
- ``Order.execution_mode`` is CHECK-constrained to the simulated pair, so even
  a bug here cannot write a row that claims a real fill.

**Market data arrives on the request; the adapter never fetches it.**
``OrderRequest`` carries the ``BookQuote`` that risk already approved. An
adapter that refetched would price against data risk never saw -- the fill
would silently disagree with the decision that authorized it -- and it would
stop being a pure function of its request, so a fill could not be reproduced
from the row that recorded it. Freshness is the caller's obligation, checked
before approval; by the time the request is built the book is a fact.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from sqlmodel import Session

from ..errors import ErrorCode, V1Error
from ..models import Position, TradeIntent, Vault
from .model import BookQuote


# The only modes that can be executed at all. Kept as a frozenset next to the
# registry so that widening it is a visible, reviewable edit.
SIMULATED_MODES = frozenset({"paper", "shadow"})


@dataclass(frozen=True)
class Balance:
    """The collateral an adapter reports for one vault."""

    vault_id: int
    asset: str
    cash: Decimal


@dataclass(frozen=True)
class OrderRequest:
    """One approved trade, together with the book it was approved against.

    ``quantity`` is separate from ``intent.requested_quantity`` because risk is
    allowed to approve a smaller size than the agent asked for. The adapter
    fills what it is handed, never what the intent wished for.
    """

    intent: TradeIntent
    book: BookQuote
    quantity: Decimal
    # Names the book that priced this order, and is stamped on the row. Empty
    # falls back to the adapter's own venue.
    venue: str = ""
    client_order_id: str = ""
    # Supplied by the caller so a replay can reproduce the fill exactly. The
    # adapter reads the clock only when this is absent.
    filled_at: datetime | None = None


@dataclass(frozen=True)
class FillResult:
    """One recorded fill, as the caller sees it."""

    fill_id: int
    order_id: int
    venue_fill_id: str
    quantity: Decimal
    price: Decimal
    notional: Decimal
    fee: Decimal
    is_maker: bool
    sequence: int
    filled_at: datetime


@dataclass(frozen=True)
class OrderResult:
    """The state of one order after an adapter call.

    A snapshot of the persisted row rather than the row itself: a caller that
    held the ORM object could edit an order or a fill without going through
    the store, which is the one thing ``orders`` exists to prevent.
    """

    order_id: int
    trade_intent_id: int
    vault_id: int
    execution_mode: str
    venue: str
    market: str
    action: str
    side: str
    order_type: str
    status: str
    quantity: Decimal
    filled_quantity: Decimal
    remaining_quantity: Decimal
    average_fill_price: Decimal | None
    fees_paid: Decimal
    rejection_code: str
    fills: tuple[FillResult, ...] = ()


@runtime_checkable
class ExecutionAdapter(Protocol):
    """What the orchestration layer is allowed to know about execution."""

    venue: str

    def get_balance(self, vault_id: int) -> Balance: ...

    def get_positions(self, vault_id: int) -> list[Position]: ...

    def submit_order(self, request: OrderRequest) -> OrderResult: ...

    def cancel_order(self, order_id: int) -> OrderResult: ...

    def get_order(self, order_id: int) -> OrderResult: ...

    def get_fills(self, order_id: int) -> list[FillResult]: ...

    # ``intent`` and ``book`` are required, not defaulted, because an adapter
    # is forbidden to author either one: the order's ``trade_intent_id`` is a
    # non-null foreign key and the book is the market data risk approved. A
    # ``None`` default would type-check clean at two arguments and then refuse
    # every such call at runtime with a 409 that reads as though the *user's*
    # request had been malformed. Declared this way, the omission is a
    # ``TypeError`` at the caller's own call site.
    def close_position(
        self,
        vault_id: int,
        market: str,
        *,
        intent: TradeIntent,
        book: BookQuote,
        quantity: Decimal | None = None,
    ) -> OrderResult: ...


def adapter_for(session: Session, vault: Vault) -> ExecutionAdapter:
    """Return the adapter for ``vault``'s mode, or refuse to execute at all.

    The imports are function-local because the adapters import the request and
    result types defined above; hoisting them would make the package import
    itself. Keeping the registry in the same module as the interface is
    deliberate -- the allowlist and the contract it serves should not be able
    to drift into separate files.
    """
    from .paper import PaperExecutionAdapter
    from .shadow import ShadowExecutionAdapter

    mode = vault.mode
    if mode == "paper":
        return PaperExecutionAdapter(session, vault)
    if mode == "shadow":
        return ShadowExecutionAdapter(session, vault)
    raise V1Error(
        409,
        ErrorCode.EXECUTION_DISABLED,
        "Execution is only available for simulated vault modes",
        {"mode": mode if isinstance(mode, str) else "", "supported": sorted(SIMULATED_MODES)},
    )
