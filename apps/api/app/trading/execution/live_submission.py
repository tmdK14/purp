"""ACTIVE testnet live-submission coordinator (Plan 6A).

This is the single seam that wires an approved order request all the way through
to the private signer and the durable order ledger:

    request -> validation + risk/preparation gate -> durable command persisted
    -> SignerDispatchClient.submit -> typed result -> order state machine
    -> (reconciliation)

It is the piece that was previously missing: the Plan 2
:class:`~app.trading.execution.submission.VenueSubmissionGateway` is *not*
production-wired, and the Plan 6A
:class:`~app.trading.execution.signer_dispatch.SignerDispatchClient` knows how to
talk to the isolated signer but nothing calls it. This coordinator calls it, and
maps its DISTINCT typed outcome onto the real
:func:`~app.trading.domain.states.assert_order_transition` order state machine and
the durable :class:`~app.trading.models.execution.OrderIntent` /
:class:`~app.trading.models.execution.VenueOrder` ledger rows.

Safety posture (the isolated signer independently enforces the venue-facing half
of every one of these too):

* **Environment gate.** The shared
  :func:`~app.trading.execution.environment_gate.assert_environment_dispatchable`
  decides whether ``request.environment`` may be dispatched to from this
  deployment (testnet always is for a testnet-bound deployment; mainnet only when
  the deployment is explicitly + completely armed). A non-dispatchable environment
  is refused BEFORE anything is persisted or dispatched. The bound
  :class:`SignerDispatchClient` additionally re-checks the gate before a byte
  leaves the process.
* **Durable command first.** The immutable ``OrderIntent`` + operational
  ``VenueOrder`` are persisted (at ``POLICY_APPROVED``) and committed BEFORE the
  signer is contacted, so a command is never lost to a crash mid-dispatch and a
  reconciler always has a row to resolve.
* **Idempotent.** The durable command is keyed by the caller's
  ``idempotency_key`` (UNIQUE on ``OrderIntent``). A duplicate key RETURNS the
  existing command and performs NO second dispatch -- placement is exactly-once.
* **Never fabricate a venue ack or a fill.** A local HTTP 200 is *not* a venue
  acknowledgement. Only a signer-returned venue acknowledgement
  (``SignerDispatchState.ACKNOWLEDGED``) advances the order to
  ``ACKNOWLEDGED`` (syntactic acceptance; real fills come from the reconciler). A
  transport error / timeout / 5xx / replay resolves to ``UNKNOWN`` (which forces
  reconciliation), never a fabricated fill or venue id. When the signer refuses
  before it could have submitted (unavailable / blocked / disabled / denied) the
  order does NOT advance past ``POLICY_APPROVED`` -- the caller safe-stops.
* **Fail closed.** No signer url / token configured resolves (inside the dispatch
  client) to ``DISABLED`` and the order stays at ``POLICY_APPROVED``; the network
  is never contacted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlmodel import Session, select

from app.trading.coordination.agent_lock import FencedLease
from app.trading.coordination.agent_lock import validate as validate_lease
from app.trading.domain.states import OrderState, assert_order_transition
from app.trading.execution.environment_gate import (
    EnvironmentNotDispatchable,
    assert_environment_dispatchable,
)
from app.trading.execution.preparation import (
    OrderPreparationGateway,
    OrderPreparationRequest,
)
from app.trading.execution.signer_dispatch import (
    SignerDispatchClient,
    SignerDispatchResult,
    SignerDispatchState,
)
from app.trading.models.execution import OrderIntent, VenueOrder
from app.trading.ports.execution import OrderIntent as ProtectedOrderIntent
from app.venues.lighter.types import MarketMeta

__all__ = [
    "LiveSubmissionCoordinator",
    "LiveSubmissionResult",
    "LiveSubmissionError",
    "EnvironmentNotPermittedError",
    "NonTestnetEnvironmentError",
]


def _now() -> datetime:
    return datetime.now(timezone.utc)


class LiveSubmissionError(Exception):
    """Base for coordinator refusals raised before any durable write / dispatch."""


class EnvironmentNotPermittedError(LiveSubmissionError):
    """Refused: the durable command's environment may not be dispatched to from
    this deployment.

    Wraps the shared environment gate's sanitized ``reasons`` (environment names
    and boolean arming state only -- never a credential, token, or payload). The
    command is refused BEFORE anything is persisted or dispatched. Testnet is
    permitted for a testnet-bound deployment; mainnet only when the deployment is
    explicitly + completely armed.
    """

    def __init__(self, environment: str, reasons: tuple[str, ...]) -> None:
        self.environment = environment
        self.reasons = tuple(reasons)
        super().__init__(
            f"refusing live submission for environment={environment!r}: "
            + "; ".join(reasons)
        )


class NonTestnetEnvironmentError(EnvironmentNotPermittedError):
    """Deprecated alias of :class:`EnvironmentNotPermittedError`.

    Retained ONLY so existing importers keep working. The environment decision is
    no longer a hard testnet-only check -- it is the shared environment gate -- so
    prefer :class:`EnvironmentNotPermittedError`. Kept a subclass so any code that
    still catches this name continues to catch the historical (non-testnet) case.
    """


@dataclass(frozen=True, slots=True)
class LiveSubmissionResult:
    """Typed, self-describing outcome of a single live submission.

    Carries no secret material. ``dispatch_state`` is ``None`` only when the
    dispatch was intentionally not performed (a duplicate idempotency key). The
    ``order_state`` is the durable lifecycle state the ``VenueOrder`` was left in.
    """

    order_intent_id: int
    venue_order_id: int
    order_state: OrderState
    dispatch_state: SignerDispatchState | None
    requires_reconciliation: bool
    duplicate: bool
    #: The venue order / submission id from a signer acknowledgement, when present.
    #: NEVER synthesized -- ``None`` unless the signer returned one.
    venue_order_id_external: str | None = None
    #: Sanitized classification code (safe to log; never a secret).
    reason: str | None = None


class LiveSubmissionCoordinator:
    """Drives one approved request from validation through to the signer + ledger.

    Construction is dependency-injected so tests (and the route) supply the
    preparation gateway; the :class:`SignerDispatchClient` is passed per call so a
    client bound to the correct account/market/fencing generation is used for each
    submission.
    """

    def __init__(
        self,
        *,
        preparation_gateway: OrderPreparationGateway | None = None,
        settings: object | None = None,
    ) -> None:
        self._prep = preparation_gateway or OrderPreparationGateway()
        # DI mirrors SignerDispatchClient: default to the app settings singleton so
        # the environment gate reads the deployment's real arming state, but tests
        # (and the route) can inject a duck-typed settings object.
        if settings is None:
            from app.config import settings as app_settings

            settings = app_settings
        self._settings = settings

    async def submit(
        self,
        session: Session,
        request: OrderPreparationRequest,
        *,
        market_meta: MarketMeta,
        dispatch_client: SignerDispatchClient,
        lease: FencedLease | None = None,
        now: datetime | None = None,
    ) -> LiveSubmissionResult:
        """Validate, persist, dispatch, and resolve a single order.

        Ordering is load-bearing:

        1. **Environment gate** -- refuse a non-dispatchable environment before
           any write (shared with the route and the signer dispatch client).
        2. **Idempotency** -- an existing command for this ``idempotency_key`` is
           returned as-is; NO second dispatch happens.
        3. **Gate + persist** -- the risk/preparation gate validates and persists
           the durable ``OrderIntent`` + ``VenueOrder`` at ``POLICY_APPROVED``,
           committed BEFORE the signer is contacted.
        4. **Dispatch** -- hand the approved intent to the private signer.
        5. **Resolve** -- map the typed dispatch result through the real order
           state machine and persist. Only a venue acknowledgement advances the
           order to ``ACKNOWLEDGED``; ``UNKNOWN`` forces reconciliation; a signer
           refusal leaves the order at ``POLICY_APPROVED`` (safe-stop).
        """
        now = now or _now()

        # (1) Environment gate -- one authoritative decision shared with the route
        # and the signer dispatch client (defense in depth; the dispatch client
        # re-checks the gate before transmitting). Refused before any durable write.
        try:
            assert_environment_dispatchable(request.environment, self._settings)
        except EnvironmentNotDispatchable as exc:
            raise EnvironmentNotPermittedError(exc.environment, exc.reasons) from exc

        # (2) Idempotency: a duplicate key returns the EXISTING durable command and
        # never dispatches a second time. Placement is exactly-once.
        existing = session.exec(
            select(OrderIntent).where(
                OrderIntent.idempotency_key == request.idempotency_key
            )
        ).first()
        if existing is not None:
            order = session.exec(
                select(VenueOrder).where(
                    VenueOrder.order_intent_id == existing.id
                )
            ).first()
            return LiveSubmissionResult(
                order_intent_id=existing.id,
                venue_order_id=order.id if order is not None else 0,
                order_state=(
                    OrderState(order.state)
                    if order is not None
                    else OrderState.POLICY_APPROVED
                ),
                dispatch_state=None,
                requires_reconciliation=False,
                duplicate=True,
                venue_order_id_external=None,
                reason="duplicate_idempotency_key",
            )

        # (3) Risk/preparation gate: validate + persist the durable command. This
        # is the immutable OrderIntent + operational VenueOrder at POLICY_APPROVED.
        # Commit so the command is durable BEFORE the signer is contacted -- a
        # crash mid-dispatch must never lose it, and the reconciler must always
        # have a row to resolve.
        prepared = self._prep.prepare(
            session, request, market_meta=market_meta, lease=lease, now=now
        )
        session.commit()

        order = session.get(VenueOrder, prepared.venue_order_id)

        # (4) Dispatch to the private signer. Re-validate the lease immediately
        # before this side effect so a worker that lost its lease cannot submit.
        if lease is not None:
            validate_lease(session, lease, now)
        intent = self._build_intent(request, prepared)
        result = await dispatch_client.submit(intent)

        # (5) Resolve the durable order from the typed dispatch result.
        self._apply_result(session, order, result, now)
        session.commit()

        return LiveSubmissionResult(
            order_intent_id=prepared.order_intent_id,
            venue_order_id=prepared.venue_order_id,
            order_state=OrderState(order.state),
            dispatch_state=result.state,
            requires_reconciliation=result.requires_reconciliation,
            duplicate=False,
            venue_order_id_external=result.venue_order_id,
            reason=result.reason,
        )

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _build_intent(
        request: OrderPreparationRequest, prepared: "PreparedOrder | None" = None
    ) -> ProtectedOrderIntent:
        """Build the protective, self-validating intent handed to the signer.

        Reuses the frozen Plan 1 contract so the protective invariants (marketable
        limit only, reduce-only reversal, post-position cap, Decimal-only) are
        re-checked at the execution boundary, not merely at preparation.
        """
        expires_at = datetime.fromtimestamp(
            request.order_expiry_ms / 1000, tz=timezone.utc
        )
        return ProtectedOrderIntent(
            user_id="",
            agent_id=str(request.live_agent_id),
            subaccount_ref=str(request.venue_account_index),
            strategy_version=str(request.strategy_version_id),
            mandate_version=str(request.mandate_version_id),
            effective_risk_version=str(request.effective_risk_authorization_id),
            market=request.market,
            side=request.side,
            order_type="marketable_limit",
            reduce_only=request.reduce_only,
            quantity=request.quantity,
            limit_price=request.limit_price,
            slippage_bps=request.slippage_bps,
            expected_pre_position=request.expected_pre_position,
            max_post_position=request.max_post_position,
            expires_at=expires_at,
            idempotency_key=request.idempotency_key,
            correlation_id=request.correlation_id,
            # Carry the allocated venue-facing id through to the signer so the
            # venue records the same client_order_index we persisted.
            client_order_index=(
                prepared.canonical_payload.client_order_index
                if prepared is not None
                else None
            ),
        )

    def _apply_result(
        self,
        session: Session,
        order: VenueOrder,
        result: SignerDispatchResult,
        now: datetime,
    ) -> None:
        """Drive the durable ``VenueOrder`` per the typed dispatch outcome.

        The mapping is deliberately conservative and NEVER fabricates:

        * ``order_state is None`` (UNAVAILABLE / BLOCKED / DISABLED / DENIED) --
          the signer refused before it could have submitted; the order does not
          advance and stays at ``POLICY_APPROVED`` (safe-stop).
        * ``ACKNOWLEDGED`` -- a real venue acknowledgement:
          ``POLICY_APPROVED -> SIGNED -> SUBMITTED -> ACKNOWLEDGED`` (each hop
          asserted by the state machine). ``venue_order_index`` is set ONLY when
          the signer returned a numeric venue id -- never synthesized.
        * ``UNKNOWN`` (transport error / timeout / 5xx / replay) -- the request
          may have been transmitted: ``POLICY_APPROVED -> SIGNED -> SUBMITTED ->
          UNKNOWN``. The reconciler owns the true status; no fill is inferred.
        """
        target = result.order_state
        if target is None:
            # Signer refused pre-submit: no order was placed. Safe-stop; the order
            # stays at POLICY_APPROVED. Never advance, never fabricate.
            return

        # The isolated signer performs sign + submit atomically, so a result that
        # reached (or may have reached) the venue means the order was signed and
        # transmitted. Walk the real lifecycle edges to that point.
        self._advance(order, OrderState.SIGNED)
        self._advance(order, OrderState.SUBMITTED)
        order.submitted_at = now

        if target is OrderState.ACKNOWLEDGED:
            self._advance(order, OrderState.ACKNOWLEDGED)
            order.acknowledged_at = now
            venue_index = self._venue_index(result.venue_order_id)
            if venue_index is not None:
                order.venue_order_index = venue_index
        elif target is OrderState.UNKNOWN:
            self._advance(order, OrderState.UNKNOWN)
            # resolved_at is intentionally NOT set: UNKNOWN is unresolved until the
            # reconciler resolves it.
        else:  # pragma: no cover - defensive: the dispatch client emits no others
            raise LiveSubmissionError(
                f"unexpected dispatch order_state {target!r}"
            )

        session.add(order)
        session.flush()

    @staticmethod
    def _advance(order: VenueOrder, target: OrderState) -> None:
        """Assert + apply one order-state transition via the real state machine."""
        assert_order_transition(OrderState(order.state), target)
        order.state = target.value

    @staticmethod
    def _venue_index(venue_order_id: str | None) -> int | None:
        """Return a numeric venue order index ONLY if the signer supplied one.

        Never fabricates: a missing or non-numeric id leaves ``venue_order_index``
        NULL, and the reconciler learns the true index later.
        """
        if venue_order_id is None:
            return None
        try:
            return int(venue_order_id)
        except (TypeError, ValueError):
            return None
