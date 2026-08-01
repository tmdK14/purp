"""VenueSubmissionGateway (Plan 2, NOT production-wired).

Accepts an already-signed request and transmits it, then records the venue's
acknowledgement or — when the outcome cannot be confirmed — marks the order
``UNKNOWN`` and stops. It has **no production wiring**: no route or worker
constructs or calls it in Plan 2. Tests drive it with signed fixture payloads
and a mocked transport.

Safety invariants (contract §UNKNOWN):

* a request that may have been transmitted but was not authoritatively
  acknowledged becomes ``UNKNOWN``;
* the gateway never resubmits — a second call on a non-``SIGNED`` order is
  refused by the order state machine;
* it never allocates a new ``client_order_index`` (it reuses the order's);
* ``UNKNOWN`` is resolved only by the reconciler, by the original
  ``client_order_index``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from sqlmodel import Session

from app.signer.port import SignedOrderRequest
from app.trading.domain.states import OrderState, assert_order_transition
from app.trading.models.execution import VenueOrder


class SubmitTransportTimeout(Exception):
    """The transport timed out; the outcome is unknown (do not resubmit)."""


class SubmitClient(Protocol):
    """Transmits an already-signed transaction. No production implementation
    is wired in Plan 2."""

    async def send_tx(self, *, tx_type: int, tx_info: str) -> dict: ...


@dataclass(frozen=True, slots=True)
class SubmissionOutcome:
    state: OrderState
    venue_order_index: int | None
    final_venue_status: int | None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class VenueSubmissionGateway:
    def __init__(self, *, submit_client: SubmitClient) -> None:
        self._client = submit_client

    async def submit(
        self, session: Session, order: VenueOrder, signed: SignedOrderRequest
    ) -> SubmissionOutcome:
        # Plan 3: sign-and-submit now happens INSIDE the isolated signer
        # boundary (services/signer VenueSigner), which independently re-reads
        # the fencing generation and applies a pre-send compare-and-set. This
        # Plan 2 gateway is retained only for the local, non-signing test path
        # and remains NOT production-wired (no route or worker constructs it);
        # a production submission cannot occur here.
        # Refuse anything that is not a freshly SIGNED order. This is what makes
        # a duplicate queue delivery or a worker restart safe: a SUBMITTED,
        # ACKNOWLEDGED, or UNKNOWN order cannot transition back to SUBMITTED, so
        # the state machine itself blocks a resubmission.
        assert_order_transition(OrderState(order.state), OrderState.SUBMITTED)
        if signed.client_order_index != order.client_order_index:
            raise ValueError(
                "signed payload client_order_index does not match the order"
            )

        order.state = OrderState.SUBMITTED.value
        order.submitted_at = _now()
        session.add(order)
        session.flush()

        try:
            response = await self._client.send_tx(
                tx_type=signed.tx_type, tx_info=signed.tx_info
            )
        except (SubmitTransportTimeout, TimeoutError):
            # Transmitted-but-unconfirmed: mark UNKNOWN and stop. No resubmit,
            # no new client_order_index. The reconciler resolves it later.
            return self._resolve(session, order, OrderState.UNKNOWN, None, None)

        code = response.get("code")
        if code is not None and code != 200:
            # Authoritative venue rejection (bad nonce/signature/margin, etc.).
            return self._resolve(
                session, order, OrderState.REJECTED, None, int(code)
            )

        # Syntactic acceptance (code 200). Execution is confirmed by the
        # reconciler, not inferred here; the order is ACKNOWLEDGED and its
        # venue_order_index (if any) and fills are resolved by reconciliation.
        venue_index = response.get("order_index")
        return self._resolve(
            session,
            order,
            OrderState.ACKNOWLEDGED,
            int(venue_index) if venue_index is not None else None,
            None,
        )

    def _resolve(
        self,
        session: Session,
        order: VenueOrder,
        target: OrderState,
        venue_order_index: int | None,
        final_status: int | None,
    ) -> SubmissionOutcome:
        assert_order_transition(OrderState(order.state), target)
        order.state = target.value
        if venue_order_index is not None:
            order.venue_order_index = venue_order_index
        if final_status is not None:
            order.final_venue_status = final_status
        if target in (OrderState.REJECTED, OrderState.UNKNOWN):
            order.resolved_at = _now()
        elif target is OrderState.ACKNOWLEDGED:
            order.acknowledged_at = _now()
        session.add(order)
        session.flush()
        return SubmissionOutcome(
            state=target,
            venue_order_index=venue_order_index,
            final_venue_status=final_status,
        )
