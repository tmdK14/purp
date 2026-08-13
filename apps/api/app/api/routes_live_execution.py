"""ACTIVE testnet live-execution route (Plan 6A).

Exposes a single authenticated POST that turns an approved order request into a
real submission through the private signer. It is the HTTP edge of the
:class:`~app.trading.execution.live_submission.LiveSubmissionCoordinator`:

    POST -> auth + ownership -> resolve governance/versions -> build durable
    command -> LiveSubmissionCoordinator.submit -> SignerDispatchClient.submit
    -> private signer (authenticated HTTP)

Safety posture:

* **Environment gate.** A request whose environment is not dispatchable from this
  deployment is refused (via the shared environment gate) before anything is
  persisted or dispatched; the coordinator and the bound signer client each
  re-check the same gate.
* **Never a synthetic success.** The response reports the DISTINCT typed dispatch
  state truthfully (``ACKNOWLEDGED`` / ``UNAVAILABLE`` / ``BLOCKED`` / ``DISABLED``
  / ``DENIED`` / ``UNKNOWN``). A signer refusal or an unconfigured signer is a
  fail-closed outcome, not a fabricated fill or venue id.
* **Fail closed.** The signer HTTP client, its settings, and the market-metadata
  source are injected dependencies whose defaults refuse rather than guess; a
  deployment must wire real ones, and tests inject an :class:`httpx.MockTransport`.

The governance version ids (strategy / mandate / effective-risk authorization) are
resolved from the agent's authoritative rows -- never trusted from the client. The
per-order risk caps (slippage, max notional) come from the in-force mandate, so a
client can never loosen them.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, AsyncIterator, Callable, Optional

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.config import settings as app_settings
from app.database import get_session
from app.services.auth import Principal, require_wallet_principal
from app.trading.coordination import (
    LockUnavailable,
    StaleFencingToken,
    WorkflowPriority,
)
from app.trading.coordination import acquire as acquire_agent_lease
from app.trading.coordination import release as release_agent_lease
from app.trading.coordination import validate as validate_agent_lease
from app.trading.execution.environment_gate import (
    EnvironmentNotDispatchable,
    assert_environment_dispatchable,
)
from app.trading.execution.live_submission import (
    EnvironmentNotPermittedError,
    LiveSubmissionCoordinator,
)
from app.trading.execution.preparation import OrderPreparationRequest
from app.trading.execution.signer_dispatch import (
    SignerAccountBinding,
    SignerDispatchClient,
    SignerDispatchError,
    SignerRequestRejected,
)
from app.trading.models.live_agent import (
    EffectiveRiskAuthorization,
    LiveAgent,
    RiskMandateVersion,
)
from app.v1.live.authz import authorize_agent
from app.v1.live.dependencies import (
    idempotency_key_header,
    resolve_user_id,
    to_http_exception,
)
from app.v1.live.errors import LiveApiError, LiveErrorCode
from app.venues.lighter.types import MarketMeta

router = APIRouter(prefix="/v1/live/execution", tags=["live-execution"])

#: The only order type permitted in V1 (marketable limit + IOC).
_ORDER_TYPE = "marketable_limit"


# --------------------------------------------------------------------------- #
# Injected fail-closed dependencies (overridden in tests / real wiring)
# --------------------------------------------------------------------------- #
async def provide_signer_http_client() -> AsyncIterator[httpx.AsyncClient]:
    """Yield the :class:`httpx.AsyncClient` used to reach the private signer.

    The default builds a real client (real network). Tests override this with an
    :class:`httpx.MockTransport`-backed client so no byte leaves the process.
    """
    client = httpx.AsyncClient()
    try:
        yield client
    finally:
        await client.aclose()


def provide_signer_settings() -> Any:
    """Return the settings object the dispatch client reads (url / token / env).

    Defaults to the app settings singleton; tests override to control the
    signer url/token and the ``lighter_environment`` guard.
    """
    return app_settings


def provide_market_meta_resolver() -> Callable[[int, str], MarketMeta]:
    """Return a ``(market_id, symbol) -> MarketMeta`` resolver.

    The default fails closed (no venue metadata source is wired here); a
    deployment injects a real resolver and tests inject a fixture one. This keeps
    market precision/quantization authoritative rather than guessed at the edge.
    """

    def _resolve(market_id: int, symbol: str) -> MarketMeta:
        raise LiveApiError(
            LiveErrorCode.EXTERNAL_GATE_BLOCKED,
            "market metadata source is not configured",
        )

    return _resolve


# --------------------------------------------------------------------------- #
# Request / response models
# --------------------------------------------------------------------------- #
class LiveOrderSubmitIn(BaseModel):
    """The durable-command inputs an authenticated caller supplies.

    Decimal fields are accepted as strings so no float ever enters a money /
    quantity value. Governance version ids and per-order risk caps are NOT
    accepted here -- they are resolved from the agent's authoritative rows. The
    idempotency key is supplied via the ``Idempotency-Key`` header, matching every
    other mutating ``/v1/live`` command.
    """

    environment: str
    account_index: int
    api_key_index: int
    market_index: int
    market: str
    side: str
    order_type: str = _ORDER_TYPE
    size: str
    price: Optional[str] = None
    reduce_only: bool = False
    expiry_ms: int
    requested_ts: int
    nonce: int = 0
    expected_pre_position: str = "0"
    max_post_position: str = "0"
    correlation_id: Optional[str] = None


class LiveOrderSubmitOut(BaseModel):
    """The truthful, typed outcome of a live submission (never a synthetic ack)."""

    order_intent_id: int
    venue_order_id: int
    order_state: str
    dispatch_state: Optional[str]
    requires_reconciliation: bool
    duplicate: bool
    venue_order_id_external: Optional[str]
    reason: Optional[str]
    requested_ts: int


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _decimal(name: str, raw: str) -> Decimal:
    try:
        return Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        raise LiveApiError(
            LiveErrorCode.VALIDATION_ERROR, f"{name} must be a decimal string"
        )


def _resolve_agent(session: Session, *, environment: str, account_index: int) -> LiveAgent:
    """Resolve the live agent that owns ``account_index`` in ``environment``."""
    agent = session.exec(
        select(LiveAgent).where(
            LiveAgent.environment == environment,
            LiveAgent.venue_account_index == account_index,
        )
    ).first()
    if agent is None:
        # Never leak existence: an unknown subaccount is a not-found.
        raise LiveApiError(LiveErrorCode.AGENT_NOT_FOUND)
    return agent


def _active_authorization(
    session: Session, live_agent_id: int
) -> EffectiveRiskAuthorization:
    row = session.exec(
        select(EffectiveRiskAuthorization).where(
            EffectiveRiskAuthorization.live_agent_id == live_agent_id,
            EffectiveRiskAuthorization.status == "active",
        )
    ).first()
    if row is None:
        raise LiveApiError(LiveErrorCode.EFFECTIVE_RISK_AUTHORIZATION_REQUIRED)
    return row


def _build_request(
    body: LiveOrderSubmitIn,
    *,
    idempotency_key: str,
    agent: LiveAgent,
    mandate: RiskMandateVersion,
    authorization: EffectiveRiskAuthorization,
) -> OrderPreparationRequest:
    """Assemble the durable command from the request + authoritative governance."""
    if body.order_type != _ORDER_TYPE:
        raise LiveApiError(
            LiveErrorCode.VALIDATION_ERROR,
            f"order_type must be {_ORDER_TYPE!r}",
        )
    if body.side not in ("buy", "sell"):
        raise LiveApiError(LiveErrorCode.VALIDATION_ERROR, "side must be buy or sell")
    if body.price is None:
        # marketable_limit requires an explicit positive limit price.
        raise LiveApiError(
            LiveErrorCode.VALIDATION_ERROR, "price is required for marketable_limit"
        )
    if agent.active_strategy_version_id is None or agent.active_mandate_version_id is None:
        raise LiveApiError(LiveErrorCode.READINESS_BLOCKED, "agent has no active versions")

    return OrderPreparationRequest(
        live_agent_id=agent.id,
        venue_account_index=body.account_index,
        api_key_index=body.api_key_index,
        strategy_version_id=agent.active_strategy_version_id,
        mandate_version_id=agent.active_mandate_version_id,
        effective_risk_authorization_id=authorization.id,
        market=body.market,
        market_id=body.market_index,
        side=body.side,
        reduce_only=body.reduce_only,
        quantity=_decimal("size", body.size),
        limit_price=_decimal("price", body.price),
        # Risk caps come from the in-force mandate -- the client cannot loosen them.
        slippage_bps=mandate.normal_slippage_bps,
        expected_pre_position=_decimal("expected_pre_position", body.expected_pre_position),
        max_post_position=_decimal("max_post_position", body.max_post_position),
        max_notional=mandate.max_single_order_notional,
        order_expiry_ms=body.expiry_ms,
        nonce=body.nonce,
        environment=body.environment,
        idempotency_key=idempotency_key,
        correlation_id=body.correlation_id or f"live:{idempotency_key}",
    )


# --------------------------------------------------------------------------- #
# Route
# --------------------------------------------------------------------------- #
@router.post("/orders", response_model=LiveOrderSubmitOut)
async def submit_live_order(
    body: LiveOrderSubmitIn,
    principal: Principal = Depends(require_wallet_principal),
    session: Session = Depends(get_session),
    idempotency_key: str = Depends(idempotency_key_header),
    http_client: httpx.AsyncClient = Depends(provide_signer_http_client),
    signer_settings: Any = Depends(provide_signer_settings),
    market_meta_resolver: Callable[[int, str], MarketMeta] = Depends(
        provide_market_meta_resolver
    ),
) -> LiveOrderSubmitOut:
    """Submit one approved order to the private signer, gated by environment.

    Fails closed with a typed state; never returns a synthetic success. The
    durable command is persisted before the signer is contacted, and only a
    signer-returned venue acknowledgement advances the order to acknowledged.
    """
    try:
        # Environment gate -- one authoritative decision (shared with the
        # coordinator + the signer dispatch client). Refuse a non-dispatchable
        # environment before any resolution / persistence / dispatch. The gate
        # reads the injected settings so a mainnet deployment must be explicitly +
        # completely armed; testnet is permitted for a testnet-bound deployment.
        try:
            assert_environment_dispatchable(body.environment, signer_settings)
        except EnvironmentNotDispatchable as exc:
            raise LiveApiError(
                LiveErrorCode.ENVIRONMENT_MISMATCH,
                "environment is not dispatchable: " + "; ".join(exc.reasons),
            )

        user_id = resolve_user_id(session, principal.address)
        if user_id is None:
            raise LiveApiError(LiveErrorCode.AUTHENTICATION_REQUIRED)

        agent = _resolve_agent(
            session, environment=body.environment, account_index=body.account_index
        )
        # Authorize ownership + subaccount through the single authz service. The
        # claimed subaccount (account_index) must match the authoritative binding.
        authorize_agent(
            session,
            live_agent_id=agent.id,
            principal_user_id=user_id,
            environment=body.environment,
            claimed_subaccount_index=body.account_index,
        )

        authorization = _active_authorization(session, agent.id)
        mandate = session.get(RiskMandateVersion, agent.active_mandate_version_id)
        if mandate is None:
            raise LiveApiError(LiveErrorCode.READINESS_BLOCKED, "agent mandate missing")

        request = _build_request(
            body, idempotency_key=idempotency_key, agent=agent, mandate=mandate,
            authorization=authorization,
        )
        market_meta = market_meta_resolver(body.market_index, body.market)

        binding = SignerAccountBinding(
            agent_id=agent.id,
            lighter_account_index=body.account_index,
            api_key_index=body.api_key_index,
            market_id=body.market_index,
            market_symbol=body.market,
        )
        # Acquire the per-agent fenced workflow lease BEFORE any dispatch. This
        # serializes the submission against every other workflow for the same live
        # agent (a concurrent or stale worker is fenced out) and yields the
        # monotonic fencing token the isolated signer independently
        # compare-and-sets as its authoritative pre-send check. Fail closed: if the
        # lock is held by an equal/higher-priority operation, or the coordination
        # backend is unavailable, refuse and dispatch NOTHING -- never fall back to
        # a constant token.
        now = datetime.now(timezone.utc)
        try:
            lease = acquire_agent_lease(
                session,
                live_agent_id=agent.id,
                holder=f"live-exec:{idempotency_key}",
                priority=WorkflowPriority.NORMAL_STRATEGY,
                now=now,
            )
        except LockUnavailable:
            raise LiveApiError(
                LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                "agent workflow is locked by another operation",
            )
        except Exception:
            # Any other failure to obtain the lease (backend unavailable, etc.)
            # fails closed: refuse rather than dispatch with an unfenced token.
            raise LiveApiError(
                LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                "could not obtain the agent workflow lease",
            )

        try:

            def _fencing_token() -> int:
                # Read FRESH on every dispatch: re-validate the lease against the
                # authoritative lock row so a generation that has advanced
                # (preemption / expiry) fails closed via StaleFencingToken rather
                # than submitting a stale token. Always positive + monotonic.
                validate_agent_lease(session, lease, datetime.now(timezone.utc))
                return lease.fencing_token

            dispatch_client = SignerDispatchClient(
                http_client=http_client,
                binding=binding,
                fencing_token_provider=_fencing_token,
                settings=signer_settings,
            )

            # Thread the same injected settings into the coordinator so all three
            # layers (route, coordinator, dispatch client) share one gate decision.
            coordinator = LiveSubmissionCoordinator(settings=signer_settings)
            try:
                result = await coordinator.submit(
                    session,
                    request,
                    market_meta=market_meta,
                    dispatch_client=dispatch_client,
                    lease=lease,
                    now=now,
                )
            except EnvironmentNotPermittedError as exc:
                raise LiveApiError(
                    LiveErrorCode.ENVIRONMENT_MISMATCH,
                    "environment is not dispatchable: " + "; ".join(exc.reasons),
                )
            except StaleFencingToken:
                # The lease was superseded mid-flight (a higher-priority workflow
                # preempted us). Nothing was dispatched under a stale token.
                raise LiveApiError(
                    LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                    "agent workflow lease was superseded",
                )
            except SignerRequestRejected:
                # The signer rejected the request itself (bad expiry/fencing/token);
                # no order was placed. Surface a typed validation failure, not an ack.
                raise LiveApiError(
                    LiveErrorCode.VALIDATION_ERROR, "signer rejected the request"
                )
            except SignerDispatchError:
                # Any other local pre-transport refusal (operation not allowed,
                # environment gate) fails closed.
                raise LiveApiError(
                    LiveErrorCode.EXTERNAL_GATE_BLOCKED, "signer refused the request"
                )
        finally:
            # Release on EVERY path so the agent is not blocked for the full lease
            # window. The coordinator commits mid-submit, so the release must be
            # committed too. A supersession here means the lease is already gone.
            try:
                release_agent_lease(session, lease, datetime.now(timezone.utc))
                session.commit()
            except StaleFencingToken:
                pass
    except LiveApiError as err:
        raise to_http_exception(err)

    return LiveOrderSubmitOut(
        order_intent_id=result.order_intent_id,
        venue_order_id=result.venue_order_id,
        order_state=result.order_state.value,
        dispatch_state=(
            result.dispatch_state.value if result.dispatch_state is not None else None
        ),
        requires_reconciliation=result.requires_reconciliation,
        duplicate=result.duplicate,
        venue_order_id_external=result.venue_order_id_external,
        reason=result.reason,
        requested_ts=body.requested_ts,
    )
