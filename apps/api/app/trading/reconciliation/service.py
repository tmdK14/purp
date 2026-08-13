"""Authoritative reconciliation service (Plan 2).

Lighter is authoritative for accepted orders, active/inactive orders, fills,
positions, collateral, and nonce progression; the local ledger is authoritative
for approvals, versions, intended action, expected state, and incident history.
This service reads authoritative venue state, ingests fills exactly once,
resolves order states, and records a typed incident for every disagreement —
never silently overwriting local state. Any UNKNOWN order, position/order
mismatch, or stale data blocks new exposure.

Writes are guarded by the per-agent fencing lease: a stale worker cannot apply
acknowledgements, fills, or reconciliation writes after losing its lease.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlmodel import Session, select

from app.trading.coordination.agent_lock import FencedLease
from app.trading.coordination.agent_lock import validate as validate_lease
from app.trading.domain.states import (
    ORDER_TERMINAL_STATES,
    OrderState,
    assert_order_transition,
)
from app.trading.models.execution import (
    BalanceSnapshot,
    OrderIntent,
    PositionSnapshot,
    ReconciliationIncident,
    VenueFill,
    VenueOrder,
)
from app.trading.models.live_agent import LiveAgent
from app.venues.lighter.precision import ticks_to_price, ticks_to_size
from app.venues.lighter.read_gateway import LighterReadGateway
from app.venues.lighter.types import MarketMeta

from . import diff

# Venue order status codes (contract §6) that mean the order is done.
# The venue reports order status as a STRING, not an enum code.
_VENUE_FILLED = "filled"
_VENUE_REJECTED_STATUSES = frozenset(
    {"rejected", "reduce-only-rejected", "margin-rejected", "position-rejected"}
)
_VENUE_CANCELLED_STATUSES = frozenset(
    {"canceled", "cancelled", "expired", "canceled-post-only", "canceled-reduce-only"}
)

# Local states that count as an open order (venue should agree they are open).
_LOCAL_OPEN_STATES = frozenset(
    {OrderState.ACKNOWLEDGED.value, OrderState.PARTIALLY_FILLED.value}
)


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    exposure_change_allowed: bool
    incidents: tuple[ReconciliationIncident, ...]


class Reconciler:
    def __init__(
        self,
        *,
        read_gateway: LighterReadGateway,
        freshness_limit_seconds: float = 30.0,
    ) -> None:
        self._reads = read_gateway
        self._freshness_limit = freshness_limit_seconds

    async def reconcile_agent(
        self,
        session: Session,
        agent: LiveAgent,
        *,
        now: datetime,
        market_data_age_seconds: float = 0.0,
        lease: FencedLease | None = None,
    ) -> ReconciliationResult:
        if lease is not None:
            validate_lease(session, lease, now)

        account_index = agent.venue_account_index
        markets = await self._reads.get_market_snapshot()
        by_market_id = {m.market_id: m for m in markets.values()}

        snapshot = await self._reads.get_account_snapshot(account_index=account_index)
        venue_fills = await self._reads.list_recent_fills(account_index=account_index)

        # 1) Ingest fills exactly once (dedupe by trade_id), then recompute each
        #    affected order's totals from ALL its fills so arrival order and
        #    duplicate delivery do not matter.
        touched_orders = self._ingest_fills(session, agent, venue_fills, by_market_id)

        # 2) Resolve order lifecycle: for each local order, look at authoritative
        #    venue state by client_order_index and advance it via reconciliation.
        await self._resolve_orders(session, agent, account_index, by_market_id)

        # 3) Recompute order totals (post state resolution) for touched orders.
        for order in touched_orders:
            self._recompute_order_totals(session, order, by_market_id)

        if lease is not None:
            validate_lease(session, lease, now)

        # 4) Build local vs venue views and diff.
        local_positions = self._local_positions(session, agent)
        venue_positions = {
            p.market_id: p.signed_size for p in snapshot.positions if p.signed_size != 0
        }
        local_open = self._local_open_orders(session, agent)
        venue_open = {
            o.client_order_index
            for o in await self._venue_open_orders(account_index)
        }
        unknown = self._unknown_orders(session, agent)

        prior_balance = self._last_balance(session, agent)
        result = diff.combine(
            diff.unknown_order_incidents(unknown),
            diff.diff_positions(local_positions, venue_positions),
            diff.diff_open_orders(local_open, venue_open),
            diff.stale_data_incident(market_data_age_seconds, self._freshness_limit),
            # Compare the venue collateral against our last recorded snapshot
            # (warning-only; the first pass has no prior and is skipped).
            diff.balance_incident(prior_balance, snapshot.balance.collateral),
        )

        # 5) Persist authoritative observations and every incident.
        self._persist_snapshots(session, agent, snapshot, now)
        incidents = self._persist_incidents(session, agent, result, now)
        session.flush()
        return ReconciliationResult(
            exposure_change_allowed=result.exposure_change_allowed,
            incidents=incidents,
        )

    # -- fill ingestion ---------------------------------------------------- #

    def _ingest_fills(self, session, agent, venue_fills, by_market_id) -> list[VenueOrder]:
        touched: dict[int, VenueOrder] = {}
        for vf in venue_fills:
            existing = session.exec(
                select(VenueFill).where(VenueFill.trade_id == vf.trade_id)
            ).first()
            if existing is not None:
                continue  # exactly-once: this trade is already recorded
            order = session.exec(
                select(VenueOrder).where(
                    VenueOrder.live_agent_id == agent.id,
                    VenueOrder.client_order_index == vf.client_order_index,
                )
            ).first()
            if order is None:
                continue  # a fill for an order we do not track — handled by diff
            meta = by_market_id.get(vf.market_id)
            size = ticks_to_size(vf.size_ticks, meta) if meta else Decimal(vf.size_ticks)
            price = ticks_to_price(vf.price_ticks, meta) if meta else Decimal(vf.price_ticks)
            fee_units = vf.taker_fee if vf.taker_fee else vf.maker_fee
            session.add(
                VenueFill(
                    venue_order_id=order.id,
                    live_agent_id=agent.id,
                    trade_id=vf.trade_id,
                    size=size,
                    price=price,
                    fee=Decimal(fee_units),
                    is_maker=bool(vf.maker_fee) and not vf.taker_fee,
                    sequence=vf.trade_id,
                    filled_at=datetime.fromtimestamp(
                        vf.timestamp_ms / 1000, tz=now_tz()
                    ),
                    payload_hash="",
                )
            )
            touched[order.id] = order
        session.flush()
        return list(touched.values())

    def _recompute_order_totals(self, session, order: VenueOrder, by_market_id) -> None:
        fills = session.exec(
            select(VenueFill).where(VenueFill.venue_order_id == order.id)
        ).all()
        if not fills:
            return
        total = sum((f.size for f in fills), Decimal(0))
        notional = sum((f.size * f.price for f in fills), Decimal(0))
        order.cumulative_filled_qty = total
        order.average_fill_price = (notional / total) if total > 0 else None
        session.add(order)
        session.flush()

    # -- order-state resolution ------------------------------------------- #

    async def _resolve_orders(self, session, agent, account_index, by_market_id) -> None:
        pending = session.exec(
            select(VenueOrder).where(
                VenueOrder.live_agent_id == agent.id,
                VenueOrder.state.in_(  # type: ignore[attr-defined]
                    [
                        OrderState.SUBMITTED.value,
                        OrderState.ACKNOWLEDGED.value,
                        OrderState.PARTIALLY_FILLED.value,
                        OrderState.UNKNOWN.value,
                    ]
                ),
            )
        ).all()
        if not pending:
            return
        for order in pending:
            view = await self._reads.get_order(
                account_index=account_index,
                client_order_index=order.client_order_index,
            )
            if view is None:
                continue  # keep UNKNOWN/pending; absence is not resolution
            target = self._target_state(view.status, view.remaining_base_ticks)
            if target is None or OrderState(order.state) == target:
                continue
            try:
                assert_order_transition(
                    OrderState(order.state), target, via_reconciliation=True
                )
            except Exception:
                continue  # never force an illegal transition; leave for incident
            if target.value in ORDER_TERMINAL_STATES_VALUES and view.remaining_base_ticks > 0:
                # Store the cancelled remainder as a Decimal domain size (not raw
                # ticks) so every quantity on the row shares one unit.
                meta = by_market_id.get(view.market_id)
                order.remaining_cancelled_qty = (
                    ticks_to_size(view.remaining_base_ticks, meta)
                    if meta is not None
                    else Decimal(view.remaining_base_ticks)
                )
            order.final_venue_status = view.status
            order.state = target.value
            session.add(order)
        session.flush()

    @staticmethod
    def _target_state(venue_status: str, remaining_ticks: int) -> OrderState | None:
        """Map the venue's STRING status onto our order state machine.

        An unrecognised status returns None so the order is left alone and
        surfaces as an incident, rather than being forced into a wrong state.
        """
        status = (venue_status or "").strip().lower()
        if status == _VENUE_FILLED:
            return OrderState.FILLED
        if status in _VENUE_REJECTED_STATUSES:
            return OrderState.REJECTED
        if status in _VENUE_CANCELLED_STATUSES:
            return OrderState.CANCELLED
        return None

    # -- local views ------------------------------------------------------ #

    def _local_positions(self, session, agent) -> dict[int, Decimal]:
        rows = session.exec(
            select(VenueOrder, OrderIntent)
            .join(OrderIntent, VenueOrder.order_intent_id == OrderIntent.id)
            .where(VenueOrder.live_agent_id == agent.id)
        ).all()
        positions: dict[int, Decimal] = {}
        for order, intent in rows:
            if order.cumulative_filled_qty == 0:
                continue
            sign = Decimal(1) if intent.side == "buy" else Decimal(-1)
            positions[intent.market_id] = (
                positions.get(intent.market_id, Decimal(0))
                + sign * order.cumulative_filled_qty
            )
        return {k: v for k, v in positions.items() if v != 0}

    def _local_open_orders(self, session, agent) -> set[int]:
        rows = session.exec(
            select(VenueOrder.client_order_index).where(
                VenueOrder.live_agent_id == agent.id,
                VenueOrder.state.in_(list(_LOCAL_OPEN_STATES)),  # type: ignore[attr-defined]
            )
        ).all()
        return set(rows)

    def _last_balance(self, session, agent) -> Decimal | None:
        """The most recent recorded collateral for this agent, if any."""
        row = session.exec(
            select(BalanceSnapshot.collateral)
            .where(BalanceSnapshot.live_agent_id == agent.id)
            .order_by(BalanceSnapshot.observed_at.desc())
        ).first()
        return row

    def _unknown_orders(self, session, agent) -> set[int]:
        rows = session.exec(
            select(VenueOrder.client_order_index).where(
                VenueOrder.live_agent_id == agent.id,
                VenueOrder.state == OrderState.UNKNOWN.value,
            )
        ).all()
        return set(rows)

    async def _venue_open_orders(self, account_index):
        # Active orders are the venue's open set.
        body = await self._reads._client.get(  # noqa: SLF001 (gateway internal reuse)
            "accountActiveOrders",
            params={"by": "index", "value": account_index},
            auth_token=self._reads._auth(account_index),  # noqa: SLF001
        )
        from app.venues.lighter.types import VenueOrderView

        return [VenueOrderView.from_wire(o) for o in body.get("orders", [])]

    # -- persistence ------------------------------------------------------ #

    def _persist_snapshots(self, session, agent, snapshot, now) -> None:
        session.add(
            BalanceSnapshot(
                live_agent_id=agent.id,
                venue_account_index=agent.venue_account_index,
                collateral=snapshot.balance.collateral,
                available_balance=snapshot.balance.available_balance,
                total_asset_value=snapshot.balance.total_asset_value,
                observed_at=now,
            )
        )
        for pos in snapshot.positions:
            session.add(
                PositionSnapshot(
                    live_agent_id=agent.id,
                    venue_account_index=agent.venue_account_index,
                    market=pos.symbol,
                    market_id=pos.market_id,
                    signed_size=pos.signed_size,
                    avg_entry_price=pos.avg_entry_price,
                    position_value=pos.position_value,
                    unrealized_pnl=pos.unrealized_pnl,
                    liquidation_price=pos.liquidation_price,
                    observed_at=now,
                )
            )
        session.flush()

    def _persist_incidents(self, session, agent, result, now):
        rows = []
        for spec in result.incidents:
            incident = ReconciliationIncident(
                live_agent_id=agent.id,
                venue_account_index=agent.venue_account_index,
                reason=spec.reason,
                severity=spec.severity,
                expected_json=spec.expected,
                observed_json=spec.observed,
                exposure_impact=spec.exposure_impact,
                corrective_action=spec.corrective_action,
                detected_at=now,
            )
            session.add(incident)
            rows.append(incident)
        session.flush()
        return tuple(rows)


# terminal-state values as a set of strings for a fast membership test
ORDER_TERMINAL_STATES_VALUES = {s.value for s in ORDER_TERMINAL_STATES}


def now_tz():
    from datetime import timezone

    return timezone.utc
