"""Testnet-only API -> private-signer submission dispatch (Plan 6A).

The trading domain hands an approved :class:`~app.trading.ports.execution.OrderIntent`
to the isolated ``purp-lighter-signer`` service (a PRIVATE, Railway
internal-network URL) over authenticated HTTP and maps the signer's response to a
DISTINCT, typed dispatch state that feeds the existing order state machine and the
reconciler.

Safety posture (defense in depth -- the isolated signer independently enforces
every one of these too):

* **Environment gate.** The shared
  :func:`~app.trading.execution.environment_gate.assert_environment_dispatchable`
  is the single authoritative decision: ``lighter_environment`` must be dispatchable
  (testnet always is for a testnet-bound deployment; mainnet only when the
  deployment is explicitly and completely armed) or :class:`SignerTestnetGuardError`
  is raised *before* any request is built. An unarmed mainnet is never contacted.
* **Operation allowlist.** Only ``create_order`` and ``cancel_order`` (the two
  operations this client emits) are permitted. Anything else -- ``withdraw``,
  ``transfer``, ``sign_bytes``, ``generic_sdk_call``, ``modify_order``,
  ``cancel_all_orders``, ... -- raises :class:`SignerOperationNotAllowed` LOCALLY,
  before a byte leaves the process. No generic signing, no funds movement, no
  arbitrary SDK call is reachable here.
* **Fail closed.** If ``signer_base_url`` or ``signer_internal_token`` is unset the
  client returns the ``DISABLED`` state; it never simulates a submission or a fill.
* **Never fabricate a fill.** A 2xx acknowledgement is *syntactic acceptance*
  only (``ACKNOWLEDGED``); real fills are discovered by the reconciler. A transport
  error / timeout / 5xx becomes ``UNKNOWN`` (which forces reconciliation), never a
  fabricated fill.
* **Idempotent retries.** ``idempotency_key`` is derived deterministically from the
  order (never random) so a retry of the same order cannot double-submit; a signer
  ``409`` (replay) resolves to the reconcile path, never a second submission.
* **No secret logging.** The internal token lives behind ``SecretStr`` and is only
  materialized into the request header; it never appears in a result, an exception
  message, or a repr. Payloads/signatures are never logged.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Callable
from uuid import uuid4

import httpx

from app.signer.lighter_boundary import (
    OrderOperation,
    SignerBoundaryError,
    assert_allowed_operation,
)
from app.trading.execution.environment_gate import (
    EnvironmentNotDispatchable,
    assert_environment_dispatchable,
)
from app.trading.domain.states import OrderState
from app.trading.ports.execution import OrderIntent

__all__ = [
    "SignerDispatchState",
    "SignerDispatchResult",
    "SignerAccountBinding",
    "SignerDispatchClient",
    "SignerDispatchError",
    "SignerTestnetGuardError",
    "SignerOperationNotAllowed",
    "SignerRequestRejected",
]

#: The order path in the private signer service.
_ORDER_PATH = "/v1/order"
#: The authentication header the signer requires on every request.
_TOKEN_HEADER = "x-internal-token"

#: The ONLY operations this dispatch client may ever emit. A strict subset of the
#: shared signer boundary allowlist -- ``modify_order`` / ``cancel_all_orders`` are
#: intentionally excluded here (this client neither builds nor needs them), so the
#: local surface is the smallest possible.
_CLIENT_ALLOWED_OPERATIONS: frozenset[str] = frozenset(
    {OrderOperation.CREATE_ORDER.value, OrderOperation.CANCEL_ORDER.value}
)


def _now_ms() -> int:
    """Wall-clock milliseconds (injected in tests for deterministic expiry)."""
    return int(time.time() * 1000)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Typed states + result
# --------------------------------------------------------------------------- #
class SignerDispatchState(StrEnum):
    """Distinct outcome of a single dispatch. Every member is a DIFFERENT state;
    none of them is a simulated fill.

    * ``ACKNOWLEDGED`` -- signer returned a 2xx venue acknowledgement (syntactic
      acceptance only; fills come from the reconciler).
    * ``UNAVAILABLE``  -- signer 503, no Lighter API key available (safe-stop).
    * ``BLOCKED``      -- signer 503, Robinhood-Lighter venue facts unverified.
    * ``DISABLED``     -- signer 503 submission disabled / not wired, OR this
      client is not configured (no base url / token) -- fail closed.
    * ``DENIED``       -- signer 403, operation or environment not allowed.
    * ``REPLAY``       -- signer 409, idempotency key already seen; resolve via
      reconciliation, NEVER resubmit.
    * ``UNKNOWN``      -- transport error / timeout / 5xx; the request may or may
      not have been transmitted, so the reconciler must resolve it.
    """

    ACKNOWLEDGED = "ACKNOWLEDGED"
    UNAVAILABLE = "UNAVAILABLE"
    BLOCKED = "BLOCKED"
    DISABLED = "DISABLED"
    DENIED = "DENIED"
    REPLAY = "REPLAY"
    UNKNOWN = "UNKNOWN"


#: Map each dispatch state to the order-lifecycle state the caller should drive the
#: DB record into (``None`` = the order does not advance; the caller safe-stops and
#: the order stays where it was, e.g. ``SIGNED``). ``ACKNOWLEDGED`` mirrors
#: :class:`~app.trading.execution.submission.VenueSubmissionGateway`: a syntactic
#: ack advances to ``ACKNOWLEDGED``; execution is confirmed only by reconciliation.
_STATE_TO_ORDER_STATE: dict[SignerDispatchState, OrderState | None] = {
    SignerDispatchState.ACKNOWLEDGED: OrderState.ACKNOWLEDGED,
    SignerDispatchState.UNAVAILABLE: None,
    SignerDispatchState.BLOCKED: None,
    SignerDispatchState.DISABLED: None,
    SignerDispatchState.DENIED: None,
    # A replay means we already submitted once; the reconciler owns resolution.
    SignerDispatchState.REPLAY: OrderState.UNKNOWN,
    SignerDispatchState.UNKNOWN: OrderState.UNKNOWN,
}


@dataclass(frozen=True, slots=True)
class SignerDispatchResult:
    """Typed, self-describing outcome of a dispatch that reached (or deliberately
    did not reach) the signer.

    Carries no secret material. ``reason`` is a short sanitized classification code
    (e.g. ``"no_api_key"``), never the raw internal token or a signature.
    """

    state: SignerDispatchState
    operation: str
    #: Venue order / submission id from a 2xx acknowledgement, when present.
    venue_order_id: str | None = None
    #: The order-lifecycle state the caller should drive the DB record into.
    order_state: OrderState | None = None
    #: True when the reconciler must resolve the true venue status (UNKNOWN /
    #: REPLAY, or an acknowledgement that carried no venue id).
    requires_reconciliation: bool = False
    #: Sanitized classification code -- safe to log; never a secret.
    reason: str | None = None
    raised_at: datetime = field(default_factory=_now)

    @property
    def is_success(self) -> bool:
        return self.state is SignerDispatchState.ACKNOWLEDGED


# --------------------------------------------------------------------------- #
# Typed exceptions (local, pre-transport refusals)
# --------------------------------------------------------------------------- #
class SignerDispatchError(Exception):
    """Base for local dispatch refusals raised before any request is transmitted.

    Messages never contain the internal token, payloads, or signatures.
    """


class SignerTestnetGuardError(SignerDispatchError):
    """Refused: ``lighter_environment`` is not dispatchable from this deployment.

    Conceptually an *environment* guard now (it wraps the shared environment gate's
    sanitized reasons): testnet is dispatchable for a testnet-bound deployment, and
    mainnet only when the deployment is explicitly + completely armed. The symbol
    keeps its historical name for backward compatibility with existing importers.
    An unarmed mainnet is never contacted from this client."""


class SignerOperationNotAllowed(SignerDispatchError):
    """Refused: the requested operation is outside this client's allowlist
    (defense in depth; the signer also denies it)."""


class SignerRequestRejected(SignerDispatchError):
    """The signer rejected the request itself (HTTP 4xx other than 403/409) before
    any order was placed -- e.g. 400 bad expiry/fencing, 401 bad token. No order
    was submitted, so this is safe to surface loudly and (after a fix) retry.

    The message carries only the status code and a sanitized reason -- never the
    token or payload.
    """

    def __init__(self, status_code: int, reason: str) -> None:
        self.status_code = status_code
        self.reason = reason
        super().__init__(f"signer rejected request (status={status_code}, reason={reason})")


def assert_operation_allowed(operation: str) -> str:
    """Return ``operation`` if this client may emit it, else raise
    :class:`SignerOperationNotAllowed`.

    Two layers: the shared signer-boundary allowlist (which explicitly denies
    withdraw/transfer/sign_bytes/generic_sdk_call/...), then this client's own
    tighter ``{create_order, cancel_order}`` surface.
    """
    try:
        assert_allowed_operation(operation)
    except SignerBoundaryError as exc:
        # Do not chain the boundary error's args into a user-facing secret path;
        # its message is already sanitized (operation name only), so re-raise a
        # typed dispatch error with the same safe text.
        raise SignerOperationNotAllowed(str(exc)) from exc
    if operation not in _CLIENT_ALLOWED_OPERATIONS:
        raise SignerOperationNotAllowed(
            f"operation {operation!r} is not emitted by the dispatch client; "
            f"only {sorted(_CLIENT_ALLOWED_OPERATIONS)} are permitted"
        )
    return operation


# --------------------------------------------------------------------------- #
# Account binding
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SignerAccountBinding:
    """The venue-account coordinates a dispatch client is bound to.

    Holds only integer indices + an optional market symbol for validation -- never
    a credential. ``market_symbol``, when set, is asserted against
    ``intent.market`` on submit so a client bound to one market cannot dispatch an
    intent for another.
    """

    agent_id: int
    lighter_account_index: int
    api_key_index: int
    market_id: int
    market_symbol: str | None = None


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class SignerDispatchClient:
    """A :class:`~app.trading.ports.execution.LiveExecutionPort`-shaped client that
    turns an approved order intent into an authenticated call to the private signer.

    Construction is dependency-injected so tests drive it with an
    :class:`httpx.MockTransport` (no real network):

    * ``http_client``            -- an :class:`httpx.AsyncClient` (transport injected).
    * ``binding``                -- the :class:`SignerAccountBinding`.
    * ``fencing_token_provider`` -- returns the current monotonic fencing token
      (must be > 0); read fresh per dispatch so a stale generation never submits.
    * ``settings``               -- defaults to the app settings singleton.
    * ``now_ms``                 -- clock (ms) injected for deterministic expiry.
    """

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        binding: SignerAccountBinding,
        fencing_token_provider: Callable[[], int],
        settings: Any = None,
        now_ms: Callable[[], int] = _now_ms,
    ) -> None:
        self._http = http_client
        self._binding = binding
        self._fencing_token_provider = fencing_token_provider
        if settings is None:
            from app.config import settings as app_settings

            settings = app_settings
        self._settings = settings
        self._now_ms = now_ms

    # -- repr: never leak the token (SecretStr also hides it, belt-and-braces) --
    def __repr__(self) -> str:  # pragma: no cover - trivial
        return (
            f"SignerDispatchClient(agent_id={self._binding.agent_id}, "
            f"market_id={self._binding.market_id})"
        )

    # ------------------------------------------------------------------ #
    # LiveExecutionPort surface
    # ------------------------------------------------------------------ #
    async def submit(self, intent: OrderIntent) -> SignerDispatchResult:
        """Dispatch a create-order for ``intent`` to the private signer."""
        if (
            self._binding.market_symbol is not None
            and intent.market != self._binding.market_symbol
        ):
            # A binding mismatch is a programming error, not a venue outcome.
            raise ValueError(
                f"intent market {intent.market!r} does not match the client's "
                f"bound market {self._binding.market_symbol!r}"
            )
        payload = self._order_payload(intent)
        # Idempotency key is derived from the order's stable idempotency_key (never
        # random), scoped by operation + account, so a retry of the SAME order is
        # idempotent and can never double-submit.
        idem = self._idempotency_key(
            OrderOperation.CREATE_ORDER.value, intent.idempotency_key
        )
        return await self.dispatch(
            operation=OrderOperation.CREATE_ORDER.value,
            payload=payload,
            idempotency_key=idem,
        )

    async def cancel(
        self,
        *,
        agent_id: str,
        venue_order_id: str,
        correlation_id: str,
    ) -> SignerDispatchResult:
        """Dispatch a cancel-order for a live order to the private signer."""
        payload = {
            "venue_order_id": venue_order_id,
            "correlation_id": correlation_id,
        }
        idem = self._idempotency_key(
            OrderOperation.CANCEL_ORDER.value, venue_order_id
        )
        return await self.dispatch(
            operation=OrderOperation.CANCEL_ORDER.value,
            payload=payload,
            idempotency_key=idem,
        )

    # ------------------------------------------------------------------ #
    # General dispatch (public so the allowlist guard is directly testable)
    # ------------------------------------------------------------------ #
    async def dispatch(
        self,
        *,
        operation: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> SignerDispatchResult:
        """Validate, build, and transmit a single signer request; classify the
        response into a typed :class:`SignerDispatchResult`.

        The three fail-closed guards run in this order, ALL before any byte is sent:

        1. operation allowlist  -> raises :class:`SignerOperationNotAllowed`;
        2. environment gate      -> raises :class:`SignerTestnetGuardError`;
        3. configured (url+token) -> returns ``DISABLED`` (fail closed).
        """
        # (0) Production emergency stop (Plan 7). When PURP_EMERGENCY_STOP_ENABLED
        #     is true, block ALL new executable commands regardless of environment,
        #     before any other guard. Additive: never enables anything.
        from app.trading.halt.production_emergency_stop import (
            assert_commands_allowed,
            evaluate_emergency_stop,
        )

        assert_commands_allowed(
            evaluate_emergency_stop(
                enabled=bool(getattr(self._settings, "emergency_stop_enabled", False)),
                environment=self._settings.lighter_environment,
            )
        )

        # (1) Local allowlist -- reject withdrawal/transfer/generic-sign/etc. BEFORE
        #     touching the transport. Defense in depth.
        assert_operation_allowed(operation)

        # (2) Environment gate -- one authoritative decision shared with the route
        #     and the submission coordinator. Testnet is dispatchable for a
        #     testnet-bound deployment; mainnet ONLY when the deployment is
        #     explicitly + completely armed. An unarmed mainnet never contacts the
        #     signer. The wire body keeps sending environment = lighter_environment.
        environment = self._settings.lighter_environment
        try:
            assert_environment_dispatchable(environment, self._settings)
        except EnvironmentNotDispatchable as exc:
            raise SignerTestnetGuardError(
                f"refusing to dispatch: lighter_environment={environment!r} is not "
                "dispatchable (" + "; ".join(exc.reasons) + ")"
            ) from exc

        # (3) Fail closed when unconfigured -- never simulate.
        base_url = (self._settings.signer_base_url or "").strip()
        token = self._settings.signer_internal_token.get_secret_value()
        if not base_url or not token:
            return SignerDispatchResult(
                state=SignerDispatchState.DISABLED,
                operation=operation,
                order_state=_STATE_TO_ORDER_STATE[SignerDispatchState.DISABLED],
                reason="signer_not_configured",
            )

        fencing_token = int(self._fencing_token_provider())
        now_ms = self._now_ms()
        body = {
            "operation": operation,
            "environment": environment,
            "agent_id": self._binding.agent_id,
            "lighter_account_index": self._binding.lighter_account_index,
            "api_key_index": self._binding.api_key_index,
            "market_id": self._binding.market_id,
            "payload": payload,
            "request_id": str(uuid4()),
            "idempotency_key": idempotency_key,
            "fencing_token": fencing_token,
            "expires_at_ms": now_ms + int(self._settings.signer_request_ttl_ms),
        }
        url = base_url.rstrip("/") + _ORDER_PATH
        headers = {_TOKEN_HEADER: token}

        try:
            response = await self._http.post(url, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError):
            # Transmitted-but-unconfirmed (or never sent): the reconciler owns the
            # true status. NEVER a fabricated fill.
            return self._result(
                SignerDispatchState.UNKNOWN, operation, reason="transport_error"
            )

        return self._classify(operation, response)

    # ------------------------------------------------------------------ #
    # Response classification
    # ------------------------------------------------------------------ #
    def _classify(
        self, operation: str, response: httpx.Response
    ) -> SignerDispatchResult:
        status = response.status_code
        if 200 <= status < 300:
            venue_order_id = self._extract_venue_order_id(response)
            return self._result(
                SignerDispatchState.ACKNOWLEDGED,
                operation,
                venue_order_id=venue_order_id,
                reason="acknowledged",
                # An ack with no venue id must still be reconciled to learn it.
                force_reconcile=venue_order_id is None,
            )
        if status == 403:
            return self._result(
                SignerDispatchState.DENIED, operation, reason="operation_or_env_denied"
            )
        if status == 409:
            # Replay: we already submitted this idempotency key. Resolve via the
            # reconciler; never resubmit.
            return self._result(
                SignerDispatchState.REPLAY, operation, reason="idempotent_replay"
            )
        if status == 503:
            state, reason = self._classify_503(self._detail(response))
            return self._result(state, operation, reason=reason)
        if status >= 500:
            # Other 5xx: outcome genuinely unknown -> reconcile.
            return self._result(
                SignerDispatchState.UNKNOWN, operation, reason="server_error"
            )
        # Any other 4xx (400 bad expiry/fencing, 401 bad token, ...). No order was
        # placed; surface loudly. The message carries only status + a safe reason.
        raise SignerRequestRejected(status, self._detail(response) or "bad_request")

    @staticmethod
    def _classify_503(detail: str) -> tuple[SignerDispatchState, str]:
        """Classify a signer 503 into UNAVAILABLE / DISABLED / BLOCKED by reason.

        Priority matters: ``"signer not wired (facts unverified)"`` contains both
        "not wired" and "unverified", and must classify as DISABLED (submission not
        wired), NOT BLOCKED. So check no-key, then disabled/not-wired, then facts.
        An unrecognized 503 fails closed to UNAVAILABLE (safe-stop).
        """
        d = detail.lower()
        if "no api key" in d or "no_api_key" in d or "missing api key" in d or "no key" in d:
            return SignerDispatchState.UNAVAILABLE, "no_api_key"
        if "not wired" in d or "submission disabled" in d or "submission_disabled" in d or "disabled" in d:
            return SignerDispatchState.DISABLED, "submission_disabled"
        if ("facts" in d and "unverified" in d) or "venue_facts_unverified" in d:
            return SignerDispatchState.BLOCKED, "venue_facts_unverified"
        return SignerDispatchState.UNAVAILABLE, "unavailable"

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        """Best-effort sanitized detail string from a FastAPI error body.

        Only the ``detail`` field (or raw text) is read; it carries a reason code,
        never a secret we sent.
        """
        try:
            data = response.json()
        except Exception:
            return (response.text or "").strip()
        if isinstance(data, dict):
            detail = data.get("detail")
            if isinstance(detail, str):
                return detail
            if detail is not None:
                return str(detail)
        return (response.text or "").strip()

    @staticmethod
    def _extract_venue_order_id(response: httpx.Response) -> str | None:
        """Pull the venue order / submission id from a 2xx acknowledgement."""
        try:
            data = response.json()
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        for key in (
            "venue_order_id",
            "order_index",
            "submission_id",
            "order_id",
            "tx_hash",
            "hash",
        ):
            value = data.get(key)
            if value is not None:
                return str(value)
        return None

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def _result(
        self,
        state: SignerDispatchState,
        operation: str,
        *,
        venue_order_id: str | None = None,
        reason: str | None = None,
        force_reconcile: bool = False,
    ) -> SignerDispatchResult:
        order_state = _STATE_TO_ORDER_STATE[state]
        requires_reconciliation = (
            state in (SignerDispatchState.UNKNOWN, SignerDispatchState.REPLAY)
            or force_reconcile
        )
        return SignerDispatchResult(
            state=state,
            operation=operation,
            venue_order_id=venue_order_id,
            order_state=order_state,
            requires_reconciliation=requires_reconciliation,
            reason=reason,
        )

    def _idempotency_key(self, operation: str, order_ref: str) -> str:
        """Deterministic idempotency key (NEVER random) so retries are idempotent.

        Scoped by operation + account + the order's own stable reference
        (``intent.idempotency_key`` for create, ``venue_order_id`` for cancel).
        """
        return f"{operation}:{self._binding.lighter_account_index}:{order_ref}"

    def _order_payload(self, intent: OrderIntent) -> dict[str, Any]:
        """Canonical create-order payload. Decimals are serialized as strings so no
        float ever enters the wire representation (matches the domain's no-float
        rule)."""
        return {
            "market": intent.market,
            "side": intent.side,
            "order_type": intent.order_type,
            "reduce_only": intent.reduce_only,
            "quantity": str(intent.quantity),
            "limit_price": str(intent.limit_price),
            "slippage_bps": str(intent.slippage_bps),
            "expires_at": intent.expires_at.isoformat(),
            "client_order_id": intent.idempotency_key,
            "correlation_id": intent.correlation_id,
            # Authoritative venue-facing order id. Without it the signer derives
            # its own from a correlation-id hash and the venue ends up labelled
            # differently from our record, breaking reconciliation's only join key.
            **(
                {"client_order_index": int(intent.client_order_index)}
                if getattr(intent, "client_order_index", None) is not None
                else {}
            ),
        }
