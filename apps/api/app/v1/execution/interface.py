"""The execution seam: one interface, no adapters, no simulation.

Everything upstream of this module -- intents, risk, orchestration -- decides
*whether* a trade may happen. Everything below it decides *how* it is filled.

Plan 1 of the live-trading program removed forward paper and shadow execution.
As of Plan 1 this seam refuses **every** mode with ``EXECUTION_DISABLED``:

- the simulated adapters (paper, shadow) were deleted and must never return;
- the live venue adapter does not exist yet -- it arrives in Plan 2 behind the
  live-only execution port (``app.trading.ports.execution``), which raises
  ``ExecutionUnavailable`` rather than ever falling back to simulation;
- a mode that is not understood must never fall through to a default adapter.

The suite's release gate (``app/tests/trading/test_no_simulation_runtime.py``)
asserts that no simulated adapter is importable and that this function refuses
all modes. Deliberate non-trading is the required Plan 1 end state: uncertain
or unavailable execution blocks new exposure, it never simulates it.

**Market data arrives on the request; an adapter never fetches it.**
``OrderRequest`` carries the ``BookQuote`` that risk already approved, so any
future adapter remains a pure function of its request and every fill can be
reproduced from the row that recorded it.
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

# Position-side vocabulary shared by intent handling. Relocated from the
# deleted paper adapter: it is a pure semantic mapping, not simulation.
OPPOSITE = {"long": "short", "short": "long"}

# The actions whose fill runs against the position rather than with it.
CLOSING_ACTIONS = frozenset({"reduce", "close"})


def fill_direction(action: str, side: str) -> str:
    """Map ``(action, side)`` to the direction the fill actually trades.

    ``side`` describes the *position*; ``action`` describes what is being done
    to it. Opening or increasing a short sells; reducing or closing one buys.
    The mapping is written down once, here, and never inlined.
    """
    if side not in OPPOSITE:
        raise V1Error(409, ErrorCode.VALIDATION_ERROR, "order side must be long or short", {"side": side})
    if action in CLOSING_ACTIONS:
        return OPPOSITE[side]
    if action in {"open", "increase"}:
        return side
    raise V1Error(
        409, ErrorCode.VALIDATION_ERROR,
        "order action must be open, increase, reduce or close", {"action": action},
    )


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
    """Refuse to execute for every vault mode (Plan 1 non-trading state).

    Forward paper and shadow execution were deleted; the live adapter does not
    exist until Plan 2 wires the live-only execution port. Until then every
    mode -- simulated, live, or unknown -- fails safely with
    ``EXECUTION_DISABLED``. There is no default adapter and no fallback to
    simulation.
    """
    mode = vault.mode
    raise V1Error(
        409,
        ErrorCode.EXECUTION_DISABLED,
        "Execution is disabled: forward simulation was removed and no live adapter is enabled",
        {"mode": mode if isinstance(mode, str) else "", "supported": []},
    )
