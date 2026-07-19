"""The trade ledger a vault's snapshot history implies.

A vault never records a trade. It records, every ~30 minutes, the allocation the
consensus wanted (`target_allocation`, signed and in [-1, +1]) and the price it
was marked at. A *trade* is what happened between two consecutive marks: the
allocation moved, so paper size changed hands at that tick's price.

Deriving rather than storing is deliberate. The ledger is a pure function of
history that is already written, already loaded by the detail endpoint, and
never pruned — so it covers every tick the vaults have ever taken, including the
ones that predate this module. A separate trades table would only have started
recording today, and could drift from the NAV series it is supposed to explain.

Realized PnL is tracked against a running average entry, on the same rules the
detail chart's entry line uses: only added exposure moves the entry, trimming
leaves it, and a flip or a move to cash starts a fresh one. Reducing legs
realize; adds do not.
"""
from __future__ import annotations

from typing import Any, Iterable, Sequence

# Allocation moves below this are rounding in the consensus, not decisions. One
# basis point of the book — a trade too small to have moved NAV meaningfully.
MIN_TRADE_DELTA = 1e-4


def _field(row: Any, name: str, default: float = 0.0) -> Any:
    """Read a snapshot field from either an ORM row or the serialized dict."""
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _action(previous: float, current: float) -> str:
    if previous == 0.0:
        return "open"
    if current == 0.0:
        return "close"
    if (previous > 0) != (current > 0):
        return "flip"
    return "add" if abs(current) > abs(previous) else "trim"


def derive_trades(
    snapshots: Sequence[Any] | Iterable[Any],
    *,
    min_delta: float = MIN_TRADE_DELTA,
) -> list[dict]:
    """Every allocation change in `snapshots`, newest first.

    `snapshots` must be ordered oldest-first — the same order the detail
    endpoint loads history in. Accepts ORM rows or the dicts it caches.
    """
    rows = list(snapshots)
    trades: list[dict] = []

    held = 0.0          # allocation carried into the current tick
    entry: float | None = None   # average entry of the open position

    for row in rows:
        target = float(_field(row, "target_allocation"))
        price = float(_field(row, "price"))
        delta = target - held

        if abs(delta) < min_delta:
            held = target
            continue

        action = _action(held, target)
        # The book the trade sizes against. NAV is marked at this tick, so it is
        # the capital the allocation change is a fraction of.
        nav = float(_field(row, "nav", 100.0))

        realized = 0.0
        if entry is not None and price > 0 and entry > 0:
            # How much of the *old* position this trade closed. A flip closes all
            # of it and opens the other way; a trim closes part; an add closes none.
            if action in {"close", "flip"}:
                closed = abs(held)
            elif action == "trim":
                closed = abs(held) - abs(target)
            else:
                closed = 0.0
            if closed > 0:
                direction = 1.0 if held > 0 else -1.0
                realized = nav * closed * direction * (price / entry - 1.0)

        # Re-step the average entry. Mirrors `withEntry` on the detail page.
        if target == 0.0:
            entry = None
        elif held == 0.0 or (held > 0) != (target > 0):
            entry = price
        elif abs(target) > abs(held) and entry is not None:
            added = abs(target) - abs(held)
            entry = (entry * abs(held) + price * added) / abs(target)

        trades.append({
            "timestamp": _field(row, "timestamp"),
            "action": action,
            # Which way the paper order went, independent of the resulting side:
            # trimming a short is a buy, adding to one is a sell.
            "side": "buy" if delta > 0 else "sell",
            "price": price,
            "delta_allocation": round(delta, 8),
            "from_allocation": round(held, 8),
            "to_allocation": round(target, 8),
            "notional_usd": round(nav * abs(delta), 8),
            "nav": round(nav, 8),
            "entry_price": round(entry, 8) if entry is not None else None,
            "realized_pnl_usd": round(realized, 8),
            # The tick's modeled crossing cost is exactly this trade's cost:
            # a tick only charges execution when the allocation moved.
            "execution_cost_usd": round(float(_field(row, "execution_cost_usd")), 8),
            "effective_voices": float(_field(row, "effective_voices")),
            "contributing_wallets": int(_field(row, "contributing_wallets", 0)),
        })

        held = target

    trades.reverse()
    return trades
