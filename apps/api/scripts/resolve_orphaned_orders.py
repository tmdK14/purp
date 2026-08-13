"""Resolve venue orders the automated reconciler is structurally unable to close.

The reconciler deliberately refuses to treat venue *absence* as resolution
(`service.py`: ``if view is None: continue  # absence is not resolution``). That
is the correct default -- an order missing from a paged/filtered read is not
evidence it died, and silently closing it would understate exposure.

But it leaves a permanent hole: orders that the venue has genuinely never heard
of can never be resolved, because the only evidence that they are dead is
exactly the absence the reconciler refuses to act on. Agent 6 accumulated seven
such rows (3 UNKNOWN, 4 ACKNOWLEDGED) whose ``client_order_index`` predates the
fix that threads the allocated index through to the signer, so they cannot even
be matched by id. They block trading: ``UNKNOWN`` trips
``unknown_orders_present``, and the evaluator rejects every risk-INCREASING
order with ``UNKNOWN_ORDER_OUTSTANDING`` while one exists.

This is the deliberate operator override for that case, and it is written to be
paranoid rather than convenient:

  * It re-reads the venue LIVE and refuses to resolve anything unless the venue
    independently confirms the account is flat -- zero position, zero open
    orders, zero realized PnL, and collateral == available balance (nothing
    locked as margin). Absence alone is NOT accepted as evidence here either;
    positive confirmation of a flat account is.
  * It refuses any order that shows a fill, a venue order index, or a state
    outside the stuck set. Anything with real execution history is left alone
    for a human.
  * It routes every write through ``assert_order_transition`` so an illegal
    transition raises instead of being forced.
  * It records a ReconciliationIncident per order, so the override is auditable
    and never looks like the reconciler did it.

Target state is CANCELLED, not EXPIRED: the reconciler maps the venue's own
"expired" status onto CANCELLED (``_VENUE_CANCELLED_STATUSES``), so CANCELLED is
what the automated path would have written. Matching the automated vocabulary
matters more for audit than the finer IOC-expiry distinction.

Dry run by default; --apply commits.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

try:
    _APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
except NameError:  # pragma: no cover
    _APP_ROOT = os.getcwd()
if _APP_ROOT not in sys.path:
    sys.path.insert(0, _APP_ROOT)

import httpx  # noqa: E402
from sqlmodel import Session, select  # noqa: E402

from app.database import engine  # noqa: E402
from app.trading.domain.states import OrderState, assert_order_transition  # noqa: E402
from app.trading.models.execution import (  # noqa: E402
    ReconciliationIncident,
    VenueOrder,
)
from app.trading.models.live_agent import LiveAgent  # noqa: E402
from app.venues.lighter.endpoint_profile import endpoint_profile  # noqa: E402

#: Only these two states are eligible. Anything else means the order has a
#: history this script is not entitled to reinterpret.
_STUCK_STATES = {OrderState.UNKNOWN.value, OrderState.ACKNOWLEDGED.value}

_TARGET = OrderState.CANCELLED


class VenueNotFlat(RuntimeError):
    """The venue does not confirm a flat account, so nothing may be resolved."""


def assert_venue_flat(*, api_url: str, account_index: int) -> dict:
    """Positively confirm the venue account has no exposure. Fails closed.

    Uses the PUBLIC account read: it needs no signing key, and the numbers that
    matter here (position, order counts, realized PnL, collateral) are all
    account-level facts the venue publishes.
    """
    url = f"{api_url.rstrip('/')}/api/v1/account"
    with httpx.Client(timeout=25.0) as http:
        r = http.get(url, params={"by": "index", "value": int(account_index)})
    if r.status_code != 200:
        raise VenueNotFlat(f"venue account read failed (status={r.status_code})")
    accounts = (r.json() or {}).get("accounts") or []
    if len(accounts) != 1:
        raise VenueNotFlat(f"expected exactly 1 account, got {len(accounts)}")
    acct = accounts[0]

    problems: list[str] = []
    if int(acct.get("pending_order_count", -1)) != 0:
        problems.append(f"pending_order_count={acct.get('pending_order_count')}")
    if int(acct.get("total_order_count", -1)) != 0:
        problems.append(f"total_order_count={acct.get('total_order_count')}")
    collateral = Decimal(str(acct.get("collateral", "-1")))
    available = Decimal(str(acct.get("available_balance", "-2")))
    if collateral != available:
        problems.append(f"collateral {collateral} != available {available} (margin locked)")
    for pos in acct.get("positions") or []:
        if Decimal(str(pos.get("position", "0"))) != 0:
            problems.append(f"open position {pos.get('symbol')}={pos.get('position')}")
        if Decimal(str(pos.get("realized_pnl", "0"))) != 0:
            problems.append(f"realized_pnl {pos.get('symbol')}={pos.get('realized_pnl')}")
    if problems:
        raise VenueNotFlat("venue is NOT flat: " + "; ".join(problems))

    print(
        f"  venue confirms FLAT: collateral={collateral} available={available} "
        f"orders={acct.get('total_order_count')} pending={acct.get('pending_order_count')}"
    )
    return acct


def resolve(session: Session, *, agent_id: int, apply: bool) -> int:
    agent = session.exec(
        select(LiveAgent).where(LiveAgent.agent_id == agent_id)
    ).first()
    if agent is None:
        print(f"no live agent for agent_id={agent_id}")
        return 1
    account_index = agent.venue_account_index
    if account_index is None:
        print("agent has no venue account index")
        return 1

    profile = endpoint_profile(agent.environment)
    print(f"agent_id={agent_id} live_agent_id={agent.id} account={account_index} "
          f"env={agent.environment}")
    try:
        acct = assert_venue_flat(api_url=profile.api_url, account_index=account_index)
    except VenueNotFlat as exc:
        print(f"REFUSING: {exc}")
        return 1

    orders = list(
        session.exec(
            select(VenueOrder)
            .where(VenueOrder.live_agent_id == agent.id)
            .where(VenueOrder.resolved_at.is_(None))
            .order_by(VenueOrder.id)
        ).all()
    )
    if not orders:
        # Deliberately does NOT return: a previous run may have resolved the
        # orders while leaving stale incidents open, and those still gate
        # trading on their own.
        print("no unresolved orders")

    now = datetime.now(timezone.utc)
    resolved = 0
    for order in orders:
        tag = f"  order id={order.id} coid={order.client_order_index} state={order.state}"
        if order.state not in _STUCK_STATES:
            print(f"{tag} -> SKIP (state not in the stuck set)")
            continue
        if order.cumulative_filled_qty != 0:
            print(f"{tag} -> SKIP (has fills: {order.cumulative_filled_qty})")
            continue
        if order.venue_order_index is not None:
            print(f"{tag} -> SKIP (has venue_order_index {order.venue_order_index})")
            continue
        try:
            assert_order_transition(
                OrderState(order.state), _TARGET, via_reconciliation=True
            )
        except Exception as exc:  # noqa: BLE001 - never force an illegal transition
            print(f"{tag} -> SKIP (illegal transition: {type(exc).__name__}: {exc})")
            continue

        session.add(
            ReconciliationIncident(
                live_agent_id=agent.id,
                venue_account_index=account_index,
                reason="UNKNOWN_ORDER",
                severity="warning",
                order_intent_id=order.order_intent_id,
                venue_order_id=order.id,
                expected_json={
                    "local_state": order.state,
                    "client_order_index": order.client_order_index,
                },
                observed_json={
                    "venue_total_order_count": acct.get("total_order_count"),
                    "venue_pending_order_count": acct.get("pending_order_count"),
                    "venue_collateral": str(acct.get("collateral")),
                    "venue_available_balance": str(acct.get("available_balance")),
                },
                exposure_impact="none: venue independently confirmed a flat account",
                corrective_action=(
                    "operator override: resolved to CANCELLED with zero fill. The "
                    "venue never recorded this order (pre-fix client_order_index), "
                    "so the reconciler could not match or resolve it."
                ),
                resolved=True,
                resolution="resolved_by_operator_override",
                detected_at=now,
                resolved_at=now,
            )
        )
        order.state = _TARGET.value
        order.resolved_at = now
        session.add(order)
        resolved += 1
        print(f"{tag} -> {_TARGET.value}")

    print(f"resolved {resolved} of {len(orders)} unresolved order(s)")

    # Resolving the orders is necessary but NOT sufficient to unblock trading:
    # `_reconciliation_fresh` is false while any unresolved CRITICAL incident
    # with an order/position reason exists, and the evaluator gates on it
    # independently of order state. The incidents that opened here describe
    # exactly the orders just closed, so leaving them open would keep the agent
    # halted over a condition that no longer exists.
    #
    # Only safe because of the two facts established above: the venue is
    # confirmed FLAT, and every one of this agent's venue orders is now
    # terminal. Under those conditions an order- or position-divergence
    # incident has nothing left to describe. Anything still unresolved after
    # this is a genuine divergence and is deliberately left for a human.
    still_open = [
        o for o in session.exec(
            select(VenueOrder)
            .where(VenueOrder.live_agent_id == agent.id)
            .where(VenueOrder.resolved_at.is_(None))
        ).all()
    ]
    closed_incidents = 0
    if still_open:
        print(f"  {len(still_open)} order(s) still unresolved -- leaving incidents open")
    else:
        incidents = session.exec(
            select(ReconciliationIncident)
            .where(ReconciliationIncident.live_agent_id == agent.id)
            .where(ReconciliationIncident.resolved == False)  # noqa: E712
            .where(ReconciliationIncident.reason.in_(
                ["UNKNOWN_ORDER", "ORDER_MISMATCH", "POSITION_MISMATCH"]
            ))
            .order_by(ReconciliationIncident.id)
        ).all()
        for inc in incidents:
            inc.resolved = True
            inc.resolution = (
                "resolved_by_operator_override: venue confirmed flat and every "
                "venue order for this agent is terminal, so the divergence this "
                "incident describes no longer exists"
            )
            inc.resolved_at = now
            session.add(inc)
            closed_incidents += 1
            print(f"  incident id={inc.id} reason={inc.reason} "
                  f"severity={inc.severity} -> resolved")
    print(f"closed {closed_incidents} stale incident(s)")

    if not apply:
        session.rollback()
        print("DRY RUN -- nothing written. Re-run with --apply to commit.")
        return 0
    session.commit()
    print("committed")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent-id", type=int, required=True)
    ap.add_argument("--apply", action="store_true", help="commit (default is a dry run)")
    args = ap.parse_args()
    with Session(engine) as session:
        return resolve(session, agent_id=args.agent_id, apply=args.apply)


if __name__ == "__main__":
    sys.exit(main())
