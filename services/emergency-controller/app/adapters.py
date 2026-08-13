"""Concrete, fail-closed adapters for the emergency controller's ports (Plan 3).

These are the real side-effecting collaborators the pure decision core
(:mod:`app.health_quorum` + :mod:`app.runner`) drives through the Protocols in
:mod:`app.ports`. There are three of them:

* :class:`SignerControlAdapter` — the controller holds no credential and signs
  nothing itself; it asks the isolated ``purp-lighter-signer`` service (a PRIVATE
  Railway internal-network URL) to cancel resting orders and to submit bounded
  reduce-only exits, authenticated with the shared internal token in the
  ``x-internal-token`` header (mirrors ``apps/api``'s reviewed dispatch client).
* :class:`VenueReadAdapter` — authoritative reconciled reads from the Lighter
  mainnet REST API. Every failure mode is fail-closed: a bad/absent read never
  fabricates a position or a price.
* :class:`HealthProbeAdapter` — reads the health of every monitored path (venue
  REST, venue market data, signer readiness, and an optional DB ping) and never
  raises out of :meth:`~HealthProbeAdapter.probe`.

Fail-closed discipline, enforced here:

* No network I/O and no environment reads happen at import; every transport is
  injected (an :class:`httpx.Client` or a ``client_factory``) so tests drive it
  with :class:`httpx.MockTransport` over sanitized fixtures.
* The signer adapter NEVER puts the internal token, the request payload, or a
  signature into an exception message or a return value — only a sanitized status
  code + short reason.
* The venue adapter uses :class:`~decimal.Decimal` for every money/size value
  (never ``float``), returns ``None``/``False`` for price/freshness on any error,
  and treats an unreadable order state as ``unknown_order_outstanding is True``
  (the safe assumption that BLOCKS submitting).

Endpoint paths + response field names below were verified against the in-repo
source of truth ``apps/api/app/venues/lighter/mainnet_facts.py`` (``ENDPOINT_PATHS``)
and the vendored official ``lighter-sdk==1.1.2`` models/APIs
(``lighter/api/account_api.py``, ``lighter/api/order_api.py``,
``lighter/models/account_position.py``, ``lighter/models/order.py``,
``lighter/models/order_book_orders.py``, ``lighter/models/simple_order.py``).
They are re-declared here (not imported) because this service is deployed in
isolation and must not depend on the ``apps/api`` package.
"""
from __future__ import annotations

import hashlib
import time
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterator, Mapping, Sequence
from uuid import uuid4

import httpx

from app.ports import ControllerPortUnavailable, HealthObservation

__all__ = [
    "SignerControlAdapter",
    "SignerAuthTokenProvider",
    "VenueReadAdapter",
    "HealthProbeAdapter",
    "RECOMMENDED_PATH_GROUPS",
    "build_signer_control",
    "build_signer_auth_token_provider",
    "build_venue_reads",
    "build_health_probe",
    "quorum_path_groups",
]

# --------------------------------------------------------------------------- #
# Verified Lighter REST endpoint paths (see module docstring for provenance).  #
# These mirror mainnet_facts.ENDPOINT_PATHS exactly; re-declared, never imported.
# --------------------------------------------------------------------------- #
_PATH_ACCOUNT = "/api/v1/account"                    # ?by=index&value=<account_index>
_PATH_ACTIVE_ORDERS = "/api/v1/accountActiveOrders"  # ?account_index=&market_id=
_PATH_ORDER_BOOK_ORDERS = "/api/v1/orderBookOrders"  # ?market_id=&limit=
_PATH_ORDER_BOOKS = "/api/v1/orderBooks"             # REST reachability probe

#: The isolated signer's order endpoint + auth header (matches apps/api dispatch).
_SIGNER_ORDER_PATH = "/v1/order"
_SIGNER_READINESS_PATH = "/readiness"
#: The isolated signer's short-lived READ auth-token minting endpoint (see
#: ``services/purp-lighter-signer/app/main.py`` ``/v1/auth-token``). The controller
#: holds no API private key, so the venue read credential is minted there.
_SIGNER_AUTH_TOKEN_PATH = "/v1/auth-token"
_TOKEN_HEADER = "x-internal-token"

#: The HTTP header the Lighter REST API expects the read auth token in. Verified
#: against the vendored official SDK ``lighter/api/order_api.py``
#: ``_account_active_orders_serialize`` — it sets ``_header_params['authorization']``
#: from the ``authorization`` (required) parameter (no ``auth`` query param is added
#: by the SDK). The observed mainnet rejection is ``20001 invalid param : auth query
#: param and Authorization header are empty``; supplying this header clears it.
_VENUE_AUTH_HEADER = "authorization"

#: Lighter business-error code(s) that specifically denote a missing/expired/invalid
#: read auth token (``20001 invalid param : auth ... empty``). Distinguished from an
#: ordinary error so the read path can force ONE token refresh + retry.
_VENUE_AUTH_ERROR_CODES: frozenset[int] = frozenset({20001})

#: Order statuses that mean "submitted but not yet resolved" — i.e. an order whose
#: fate is UNKNOWN. Their presence blocks submitting another reduce-only exit.
#: Verified against lighter/models/order.py ``status`` enum.
_UNRESOLVED_ORDER_STATUSES: frozenset[str] = frozenset({"pending", "in-progress"})

_DEFAULT_TIMEOUT_SECONDS = 5.0


def _sanitize(text: str, *, limit: int = 120) -> str:
    """Clamp a reason string so no oversized/secret-bearing body can leak.

    Only ever applied to sanitized reason codes / status text; never to a payload
    or a token (those are never passed here in the first place).
    """
    flat = " ".join(str(text).split())
    return flat[:limit]


def _detail(response: httpx.Response) -> str:
    """Best-effort sanitized ``detail`` reason from a FastAPI/venue error body.

    Reads ONLY the ``detail`` / ``message`` field (a reason code by contract),
    never a secret we sent. Falls back to an empty string.
    """
    try:
        data = response.json()
    except Exception:
        return ""
    if isinstance(data, dict):
        for key in ("detail", "message"):
            value = data.get(key)
            if isinstance(value, str):
                return _sanitize(value)
            if value is not None:
                return _sanitize(str(value))
    return ""


def _to_decimal(raw: Any) -> Decimal:
    """Parse a venue numeric field into :class:`Decimal` (never ``float``).

    The value is stringified first so a JSON float can never introduce binary
    rounding error; an unparseable value raises to force a fail-closed path.
    """
    if isinstance(raw, float):
        # Venue money/size fields are decimal strings; a float here is unexpected.
        # Route through ``repr`` so we still avoid binary-float arithmetic.
        raw = repr(raw)
    try:
        return Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"unparseable numeric field: {raw!r}") from exc


# --------------------------------------------------------------------------- #
# Signer control plane adapter.                                                #
# --------------------------------------------------------------------------- #
class SignerControlAdapter:
    """Concrete :class:`~app.ports.SignerControlPort` over the isolated signer.

    Speaks the signer's ``POST /v1/order`` contract (see
    ``services/purp-lighter-signer/app/main.py`` ``OrderRequest`` /
    ``sign_order_logic``), authenticating with the shared internal token in the
    ``x-internal-token`` header over Railway private networking — exactly as the
    reviewed ``apps/api`` dispatch client does. The controller holds no credential
    and signs nothing itself.

    Fail-closed:

    * ``submit_reduce_only`` REFUSES a plan that is not explicitly reduce-only and
      sends NOTHING.
    * a missing/non-positive fencing token REFUSES rather than submitting.
    * a non-2xx response, an ack that does not clearly indicate acceptance, or any
      transport error / timeout raises :class:`ControllerPortUnavailable` with a
      SANITIZED message (status code + short reason only — never the token, the
      payload, or a signature).
    """

    def __init__(
        self,
        *,
        base_url: str,
        internal_token: str,
        environment: str,
        account_index: int,
        api_key_index: int,
        market_id: int,
        client: httpx.Client | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        request_ttl_ms: int = 15000,
        fencing_token_provider: Callable[[], int],
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._token = internal_token or ""
        self._environment = environment
        self._account_index = int(account_index)
        self._api_key_index = int(api_key_index)
        self._market_id = int(market_id)
        self._client = client
        self._client_factory = client_factory
        self._request_ttl_ms = int(request_ttl_ms)
        self._fencing_token_provider = fencing_token_provider
        if now_ms is None:
            import time

            now_ms = lambda: int(time.time() * 1000)  # noqa: E731
        self._now_ms = now_ms

    # never leak the token in a repr
    def __repr__(self) -> str:  # pragma: no cover - trivial
        return (
            f"SignerControlAdapter(account_index={self._account_index}, "
            f"market_id={self._market_id}, environment={self._environment!r})"
        )

    # ------------------------------------------------------------------ port
    def is_available(self) -> bool:
        """True only when base_url + token are set AND a transport exists. Never raises."""
        try:
            has_transport = self._client is not None or self._client_factory is not None
            return bool(self._base_url) and bool(self._token) and has_transport
        except Exception:
            return False

    def cancel_order(self, agent_id: str, venue_order_id: str) -> None:
        """Ask the signer to cancel one resting order (operation ``cancel_order``)."""
        if not self.is_available():
            raise ControllerPortUnavailable("signer not configured; refusing to cancel")
        payload = {
            "venue_order_id": str(venue_order_id),
            "correlation_id": f"emergency-cancel:{agent_id}",
        }
        idem = self._idempotency_key("cancel_order", str(venue_order_id))
        self._dispatch(
            operation="cancel_order",
            agent_id=agent_id,
            payload=payload,
            idempotency_key=idem,
        )

    def submit_reduce_only(self, agent_id: str, plan: object) -> str:
        """Submit a bounded reduce-only exit (operation ``create_order``).

        The plan MUST be reduce-only; otherwise we raise and send NOTHING. Returns
        the venue submission reference from a successful ack.
        """
        if not self.is_available():
            raise ControllerPortUnavailable("signer not configured; refusing to submit")
        # Refuse a non-reduce-only plan BEFORE building or sending anything.
        if getattr(plan, "reduce_only", False) is not True:
            raise ControllerPortUnavailable(
                "refusing to submit a plan that is not explicitly reduce-only"
            )

        is_ask = bool(getattr(plan, "is_ask"))
        quantity = getattr(plan, "quantity")
        limit_price = getattr(plan, "limit_price")
        slippage_bps = getattr(plan, "slippage_bps")

        idem = self._idempotency_key(
            "create_order",
            # A deterministic fingerprint of the concrete action. A retry of the
            # SAME action (identical side/qty/price/slippage) reuses the key; a
            # widened retry is a DIFFERENT action and gets a different key.
            self._plan_ref(agent_id, is_ask, quantity, limit_price, slippage_bps),
        )
        payload = {
            "side": "sell" if is_ask else "buy",
            "quantity": str(quantity),
            "limit_price": str(limit_price),
            "slippage_bps": str(slippage_bps),
            # Explicit reduce-only — the signer re-enforces it independently.
            "reduce_only": True,
            "order_type": "LIMIT",
            # Deterministic client-order id so the signer derives the SAME
            # client_order_index on a retry (idempotent at the venue too).
            "client_order_id": idem,
            "correlation_id": f"emergency-exit:{agent_id}",
        }
        ack = self._dispatch(
            operation="create_order",
            agent_id=agent_id,
            payload=payload,
            idempotency_key=idem,
        )
        return self._submission_ref(ack)

    # -------------------------------------------------------------- internals
    def _dispatch(
        self,
        *,
        operation: str,
        agent_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Build the full signer envelope, POST it, and validate the ack.

        Raises :class:`ControllerPortUnavailable` (sanitized) on any non-2xx, on an
        ack that does not clearly indicate acceptance, or on any transport error.
        """
        fencing_token = int(self._fencing_token_provider())
        if fencing_token <= 0:
            # A stale/zero generation must never submit.
            raise ControllerPortUnavailable("fencing token unavailable; refusing to act")

        now_ms = int(self._now_ms())
        body = {
            "operation": operation,
            "environment": self._environment,
            "agent_id": _agent_id_int(agent_id),
            "lighter_account_index": self._account_index,
            "api_key_index": self._api_key_index,
            "market_id": self._market_id,
            "payload": payload,
            "request_id": str(uuid4()),
            "idempotency_key": idempotency_key,
            "fencing_token": fencing_token,
            "expires_at_ms": now_ms + self._request_ttl_ms,
        }
        url = self._base_url + _SIGNER_ORDER_PATH
        headers = {_TOKEN_HEADER: self._token}

        try:
            with self._http() as client:
                response = client.post(url, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPError) as exc:
            # Transmitted-but-unconfirmed OR never sent — the controller fails
            # closed and retries. Never surface the token/payload/exception body.
            raise ControllerPortUnavailable(
                f"signer transport error for {operation}"
            ) from exc

        status = response.status_code
        if not (200 <= status < 300):
            reason = _detail(response)
            raise ControllerPortUnavailable(
                _sanitize(f"signer rejected {operation}: status={status} reason={reason}")
            )
        return self._parse_ack(operation, response)

    @staticmethod
    def _parse_ack(operation: str, response: httpx.Response) -> dict[str, Any]:
        """A 2xx ack must clearly indicate acceptance, else fail closed."""
        try:
            data = response.json()
        except Exception as exc:
            raise ControllerPortUnavailable(
                f"signer returned a non-JSON ack for {operation}"
            ) from exc
        if not isinstance(data, dict) or data.get("status") != "submitted":
            raise ControllerPortUnavailable(
                _sanitize(f"signer ack did not confirm acceptance for {operation}")
            )
        return data

    @staticmethod
    def _submission_ref(ack: dict[str, Any]) -> str:
        """The opaque venue submission reference from a successful ack.

        Prefers the public ``submission_tx_hash``; falls back to a correlation
        handle so the caller always has a non-empty reference for reconciliation.
        The signer deliberately assigns no venue order index (the sequencer does),
        so an ack with only ``requires_reconciliation`` is still valid acceptance.
        """
        tx_hash = ack.get("submission_tx_hash")
        if tx_hash is not None and str(tx_hash):
            return str(tx_hash)
        code = ack.get("code")
        if code is not None:
            return f"submitted:code={code}:reconcile"
        return "submitted:reconcile"

    def _idempotency_key(self, operation: str, ref: str) -> str:
        """Deterministic idempotency key (NEVER random) so retries never double-submit.

        Scoped by operation + bound account + a stable per-action reference, exactly
        like the reviewed apps/api dispatch client.
        """
        return f"{operation}:{self._account_index}:{ref}"

    @staticmethod
    def _plan_ref(
        agent_id: str,
        is_ask: bool,
        quantity: Any,
        limit_price: Any,
        slippage_bps: Any,
    ) -> str:
        """Stable fingerprint of a concrete reduce-only action (retry-safe)."""
        raw = f"{agent_id}|{is_ask}|{quantity}|{limit_price}|{slippage_bps}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    @contextmanager
    def _http(self) -> Iterator[httpx.Client]:
        if self._client is not None:
            yield self._client
            return
        if self._client_factory is not None:
            client = self._client_factory()
            try:
                yield client
            finally:
                client.close()
            return
        raise ControllerPortUnavailable("signer transport not configured")


def _agent_id_int(agent_id: str) -> int:
    """Coerce the controller's string agent id into the signer's integer field.

    The signer's ``OrderRequest.agent_id`` is an ``int``. A numeric agent id maps
    directly; a non-numeric one maps to a stable non-negative int derived from its
    hash so a retry always produces the SAME value.
    """
    try:
        return int(agent_id)
    except (TypeError, ValueError):
        digest = hashlib.sha256(str(agent_id).encode("utf-8")).digest()[:7]
        return int.from_bytes(digest, "big")


# --------------------------------------------------------------------------- #
# Signer auth-token provider — mints + caches short-lived READ credentials.    #
# --------------------------------------------------------------------------- #
class _VenueAuthRequired(ValueError):
    """The venue rejected the request for a missing/expired/invalid read token.

    A :class:`ValueError` subclass so any generic ``except Exception`` on a read
    path still fails closed, while the authenticated read path can catch THIS
    specifically to force a single token refresh + retry.
    """


class SignerAuthTokenProvider:
    """Mints + caches a short-lived Lighter READ auth token via the isolated signer.

    The controller holds no API private key, so it cannot mint a Lighter read token
    itself. It POSTs the signer's ``/v1/auth-token`` (authenticated with the shared
    ``x-internal-token`` over Railway private networking, exactly like the order
    dispatch path) and caches the returned token in memory until shortly before it
    expires (``refresh_margin_seconds``). :meth:`invalidate` drops the cache so the
    next :meth:`token` re-mints — used when the venue rejects a token as expired.

    Fail-closed: any transport error, non-2xx, or malformed ack raises
    :class:`ControllerPortUnavailable` (sanitized — never the token or the internal
    secret). The token is NEVER logged, put in an exception, or in a repr.
    """

    def __init__(
        self,
        *,
        base_url: str,
        internal_token: str,
        account_index: int,
        api_key_index: int,
        client: httpx.Client | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        deadline_seconds: int = 600,
        refresh_margin_seconds: float = 60.0,
        now: Callable[[], float] | None = None,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._internal_token = internal_token or ""
        self._account_index = int(account_index)
        self._api_key_index = int(api_key_index)
        self._client = client
        self._client_factory = client_factory
        self._deadline_seconds = int(deadline_seconds)
        self._refresh_margin_ms = int(float(refresh_margin_seconds) * 1000)
        if now is None:
            import time

            now = time.time
        self._now = now
        # In-memory cache only; never persisted, never logged.
        self._cached_token: str | None = None
        self._expires_at_ms: int | None = None

    def __repr__(self) -> str:  # pragma: no cover - trivial
        # NEVER leak the token or the internal secret in a repr.
        return (
            f"SignerAuthTokenProvider(account_index={self._account_index}, "
            f"api_key_index={self._api_key_index})"
        )

    def token(self) -> str:
        """A valid read token, minting a fresh one only when needed.

        Returns the cached token while it is still comfortably in-life (more than
        ``refresh_margin_seconds`` before expiry); otherwise mints a new one. Raises
        :class:`ControllerPortUnavailable` on any mint failure.
        """
        now_ms = int(float(self._now()) * 1000)
        if self._cached_token is not None and self._expires_at_ms is not None:
            if now_ms < self._expires_at_ms - self._refresh_margin_ms:
                return self._cached_token
        return self._fetch()

    def invalidate(self) -> None:
        """Drop the cached token so the next :meth:`token` re-mints (e.g. after the
        venue rejects it as expired)."""
        self._cached_token = None
        self._expires_at_ms = None

    # -------------------------------------------------------------- internals
    def _fetch(self) -> str:
        if not self._base_url or not self._internal_token:
            raise ControllerPortUnavailable("signer auth-token not configured")
        body = {
            "account_index": self._account_index,
            "api_key_index": self._api_key_index,
            "deadline_seconds": self._deadline_seconds,
        }
        url = self._base_url + _SIGNER_AUTH_TOKEN_PATH
        headers = {_TOKEN_HEADER: self._internal_token}
        try:
            with self._http() as client:
                response = client.post(url, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPError) as exc:
            # Never surface the internal secret or the exception body.
            raise ControllerPortUnavailable("signer auth-token transport error") from exc

        status = response.status_code
        if not (200 <= status < 300):
            reason = _detail(response)
            raise ControllerPortUnavailable(
                _sanitize(f"signer auth-token rejected: status={status} reason={reason}")
            )
        try:
            data = response.json()
        except Exception as exc:
            raise ControllerPortUnavailable(
                "signer returned a non-JSON auth-token ack"
            ) from exc
        if not isinstance(data, dict):
            raise ControllerPortUnavailable("signer auth-token ack malformed")
        token = data.get("auth_token")
        if not isinstance(token, str) or not token:
            raise ControllerPortUnavailable("signer auth-token ack missing token")
        expires_at_ms = data.get("expires_at_ms")
        try:
            expires_int = int(expires_at_ms)
        except (TypeError, ValueError):
            # Fall back to a conservative local expiry so caching still refreshes.
            expires_int = int(float(self._now()) * 1000) + self._deadline_seconds * 1000
        self._cached_token = token
        self._expires_at_ms = expires_int
        return token

    @contextmanager
    def _http(self) -> Iterator[httpx.Client]:
        if self._client is not None:
            yield self._client
            return
        if self._client_factory is not None:
            client = self._client_factory()
            try:
                yield client
            finally:
                client.close()
            return
        raise ControllerPortUnavailable("signer auth-token transport not configured")


# --------------------------------------------------------------------------- #
# Venue read adapter.                                                          #
# --------------------------------------------------------------------------- #
class VenueReadAdapter:
    """Concrete :class:`~app.ports.VenueReadPort` over the Lighter mainnet REST API.

    Bound to exactly one ``account_index`` + ``market_id``; the ``agent_id``
    argument is informational (the coordinates are fixed at construction). All
    numeric money/size values are :class:`Decimal`.

    Fail-closed semantics on ANY error/timeout/malformed response:

    * ``reference_price`` returns ``None`` and ``book_is_fresh`` returns ``False``
      (never a stale or guessed price);
    * ``unknown_order_outstanding`` returns ``True`` (the safe assumption that
      BLOCKS submitting);
    * ``reconciled_position`` and ``open_order_ids`` RAISE
      :class:`ControllerPortUnavailable` (the controller catches and fails closed).
    """

    def __init__(
        self,
        *,
        base_url: str,
        account_index: int,
        market_id: int,
        client: httpx.Client | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        book_staleness_seconds: float = 10.0,
        auth_token_provider: "SignerAuthTokenProvider | None" = None,
        now: Callable[[], float] | None = None,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._account_index = int(account_index)
        self._market_id = int(market_id)
        self._client = client
        self._client_factory = client_factory
        self._book_staleness_seconds = float(book_staleness_seconds)
        # Optional: mints the short-lived READ token that the venue requires for
        # account-private endpoints (e.g. accountActiveOrders). When absent, those
        # endpoints are called unauthenticated (unchanged behaviour) — the venue
        # rejects them, which fails closed exactly as before.
        self._auth_token_provider = auth_token_provider
        if now is None:
            import time

            now = time.monotonic
        self._now = now
        # Freshness bookkeeping: the last successful reference-price fetch. Cleared
        # on any failure so a stale price can never look fresh.
        self._last_price: Decimal | None = None
        self._last_price_at: float | None = None

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return (
            f"VenueReadAdapter(account_index={self._account_index}, "
            f"market_id={self._market_id})"
        )

    # ------------------------------------------------------------------ port
    def reconciled_position(self, agent_id: str) -> Decimal:
        """Signed reconciled position for the bound market (long > 0). Raises on error.

        Reads ``GET /api/v1/account?by=index&value=<account_index>`` and locates the
        :class:`AccountPosition` for ``market_id``. A successful read with no
        position entry for the market means FLAT (``Decimal(0)`` — authoritative,
        not a guess). Any transport/HTTP/business/parse failure fails closed.
        """
        try:
            body = self._get(
                _PATH_ACCOUNT, params={"by": "index", "value": self._account_index}
            )
            positions = self._positions(body)
            for pos in positions:
                if int(pos.get("market_id")) == self._market_id:
                    size = _to_decimal(pos.get("position"))
                    sign = int(pos.get("sign", 1))
                    signed = size.copy_abs()
                    return -signed if sign < 0 else signed
            # No position for this market -> authoritatively flat.
            return Decimal(0)
        except ControllerPortUnavailable:
            raise
        except Exception as exc:
            raise ControllerPortUnavailable(
                "authoritative position read failed"
            ) from exc

    def reference_price(self, agent_id: str) -> Decimal | None:
        """Fresh top-of-book mid price, or ``None`` on any error/stale book.

        Reads ``GET /api/v1/orderBookOrders?market_id=<id>&limit=1`` and returns the
        mid of the best bid and best ask. A one-sided or empty book, or any
        failure, returns ``None`` and clears the freshness bookkeeping so
        :meth:`book_is_fresh` reports ``False``.
        """
        try:
            body = self._get(
                _PATH_ORDER_BOOK_ORDERS,
                params={"market_id": self._market_id, "limit": 1},
            )
            asks = body.get("asks") or []
            bids = body.get("bids") or []
            if not asks or not bids:
                # One-sided / empty book — never guess a mark.
                self._clear_price()
                return None
            best_ask = _to_decimal(asks[0].get("price"))
            best_bid = _to_decimal(bids[0].get("price"))
            if best_ask <= 0 or best_bid <= 0:
                self._clear_price()
                return None
            mid = (best_ask + best_bid) / Decimal(2)
            self._last_price = mid
            self._last_price_at = float(self._now())
            return mid
        except Exception:
            self._clear_price()
            return None

    def book_is_fresh(self, agent_id: str) -> bool:
        """Whether the most recent :meth:`reference_price` fetch is still fresh.

        True only when the last reference-price fetch SUCCEEDED and happened within
        ``book_staleness_seconds`` of now. Any error returns ``False``.
        """
        try:
            if self._last_price is None or self._last_price_at is None:
                return False
            age = float(self._now()) - self._last_price_at
            return 0 <= age <= self._book_staleness_seconds
        except Exception:
            return False

    def unknown_order_outstanding(self, agent_id: str) -> bool:
        """Whether an order in an UNKNOWN (unresolved) state is outstanding.

        Reads active orders and returns ``True`` if any is ``pending`` /
        ``in-progress`` (submitted but not yet resolved). On ANY failure returns
        ``True`` — the safe assumption that BLOCKS submitting another exit.
        """
        try:
            orders = self._active_orders()
            for order in orders:
                status = str(order.get("status", "")).lower()
                if status in _UNRESOLVED_ORDER_STATUSES:
                    return True
            return False
        except Exception:
            # Cannot confirm order state -> assume an unknown order is outstanding.
            return True

    def open_order_ids(self, agent_id: str) -> Sequence[str]:
        """Every open order's venue id for the bound market. Raises on error.

        Reads ``GET /api/v1/accountActiveOrders?account_index=&market_id=`` and
        returns each order's ``order_index`` as a string. A failure fails closed by
        raising (the controller tolerates a cancel-listing failure and proceeds).
        """
        try:
            orders = self._active_orders()
            return [str(order.get("order_index")) for order in orders]
        except ControllerPortUnavailable:
            raise
        except Exception as exc:
            raise ControllerPortUnavailable("open-order listing failed") from exc

    # -------------------------------------------------------------- internals
    def _active_orders(self) -> list[dict[str, Any]]:
        params = {"account_index": self._account_index, "market_id": self._market_id}
        body = self._get_authenticated(_PATH_ACTIVE_ORDERS, params=params)
        orders = body.get("orders")
        if not isinstance(orders, list):
            raise ValueError("active-orders response missing 'orders' list")
        return [o for o in orders if isinstance(o, dict)]

    def _get_authenticated(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """GET an account-private endpoint, sending the venue read token when a
        provider is configured, with ONE refresh + retry on an auth rejection.

        Without a provider the request is sent unauthenticated (unchanged behaviour;
        the venue will reject an account-private read, which fails closed). A
        token-fetch failure propagates (never a silent empty read).
        """
        if self._auth_token_provider is None:
            return self._get(path, params=params)
        token = self._auth_token_provider.token()  # may raise -> fail closed
        try:
            return self._get(
                path, params=params, headers={_VENUE_AUTH_HEADER: token}
            )
        except _VenueAuthRequired:
            # The venue rejected THIS token as missing/expired/invalid — force a
            # single re-mint and retry once. A second rejection propagates.
            self._auth_token_provider.invalidate()
            token = self._auth_token_provider.token()  # may raise -> fail closed
            return self._get(
                path, params=params, headers={_VENUE_AUTH_HEADER: token}
            )

    @staticmethod
    def _positions(body: dict[str, Any]) -> list[dict[str, Any]]:
        """Positions list from a ``DetailedAccounts`` (or single-account) body."""
        accounts = body.get("accounts")
        if isinstance(accounts, list) and accounts:
            account = accounts[0]
        else:
            account = body  # single-account shape defensively
        if not isinstance(account, dict):
            raise ValueError("account response has no account object")
        positions = account.get("positions")
        if positions is None:
            return []
        if not isinstance(positions, list):
            raise ValueError("account response 'positions' is not a list")
        return [p for p in positions if isinstance(p, dict)]

    def _clear_price(self) -> None:
        self._last_price = None
        self._last_price_at = None

    def _get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """GET a Lighter REST endpoint, returning the decoded JSON dict.

        Raises on transport error, any non-2xx HTTP status, a non-dict body, or a
        Lighter business error (``code != 200``). The caller maps these to the
        appropriate fail-closed outcome. A missing/expired/invalid read token — an
        HTTP ``401``/``403`` or the ``20001`` business error — raises the more
        specific :class:`_VenueAuthRequired` (a ``ValueError`` subclass) so the
        authenticated read path can refresh the token and retry once.
        """
        url = self._base_url + path
        with self._http() as client:
            response = client.get(url, params=params, headers=headers)
        status = response.status_code
        if status in (401, 403):
            raise _VenueAuthRequired(f"venue auth rejected for {path}")
        if status < 200 or status >= 300:
            raise ValueError(f"venue returned status {status} for {path}")
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError(f"unexpected JSON shape for {path}")
        code = body.get("code")
        if code is not None and int(code) != 200:
            # Lighter wraps AppErr rejections as code != 200 even on HTTP 200.
            if int(code) in _VENUE_AUTH_ERROR_CODES:
                raise _VenueAuthRequired(f"venue auth error code={code} for {path}")
            raise ValueError(f"venue business error code={code} for {path}")
        return body

    @contextmanager
    def _http(self) -> Iterator[httpx.Client]:
        if self._client is not None:
            yield self._client
            return
        if self._client_factory is not None:
            client = self._client_factory()
            try:
                yield client
            finally:
                client.close()
            return
        raise ValueError("venue transport not configured")


# --------------------------------------------------------------------------- #
# Health probe adapter.                                                        #
# --------------------------------------------------------------------------- #
#: The recommended path-name -> group mapping for wiring the HealthQuorum. Venue
#: REST and venue market-data are the SAME provider, so they share the ``venue``
#: group and cannot masquerade as two independent failures; the signer and the
#: database are independent providers with their own groups.
RECOMMENDED_PATH_GROUPS: dict[str, str] = {
    "venue_rest": "venue",
    "venue_market_data": "venue",
    "signer": "signer",
    "database": "database",
}

#: Substrings in a signer readiness ``reason`` that denote a genuine
#: integrity/credential incident (critical), as opposed to ordinary unavailability
#: (submission disabled / facts unverified / environment unarmed — NOT critical).
_CRITICAL_READINESS_MARKERS: tuple[str, ...] = (
    "integrity",
    "corrupt",
    "tamper",
    "credential_failure",
    "custody_failure",
)


@dataclass(frozen=True, slots=True)
class _ProbeCheck:
    """One health sub-check: its emitted path name and the callable that runs it."""

    path: str
    run: Callable[[], HealthObservation]


class HealthProbeAdapter:
    """Concrete :class:`~app.ports.HealthProbePort`.

    :meth:`probe` returns a mapping of health-path name ->
    :class:`~app.ports.HealthObservation` for, at minimum, venue REST reachability,
    venue order-book/market data, signer ``/readiness``, and (when a ``db_ping`` is
    provided) a database ping. A sub-check that raises or times out yields
    ``HealthObservation(healthy=False)`` — never healthy, and never an exception
    out of :meth:`probe`.

    Path grouping: name the venue-derived paths so the caller can group them
    together (see :data:`RECOMMENDED_PATH_GROUPS` / :meth:`recommended_path_groups`)
    — a single venue outage then counts as ONE independent failure, not two.

    ``critical`` rule (bypasses the 45s grace window and fails closed immediately)
    is set ONLY for a genuine integrity/credential signal from the SIGNER:

    * an HTTP ``401``/``403`` from the signer (a credential rejection), or
    * a signer ``/readiness`` body whose ``reason`` denotes an integrity/custody
      incident (see :data:`_CRITICAL_READINESS_MARKERS`).

    Ordinary unavailability — a venue outage, a DB hiccup, a signer that is simply
    ``ready=false`` because submission is disabled / venue facts are unverified /
    the environment is unarmed, or any transport error — is unhealthy but NEVER
    critical. Availability alone must not bypass the sustained-failure window.
    """

    def __init__(
        self,
        *,
        venue_base_url: str,
        signer_base_url: str,
        signer_internal_token: str = "",
        market_id: int,
        db_ping: Callable[[], object] | None = None,
        client: httpx.Client | None = None,
        client_factory: Callable[[], httpx.Client] | None = None,
        venue_rest_path: str = "venue_rest",
        venue_market_data_path: str = "venue_market_data",
        signer_path: str = "signer",
        database_path: str = "database",
    ) -> None:
        self._venue_base_url = (venue_base_url or "").strip().rstrip("/")
        self._signer_base_url = (signer_base_url or "").strip().rstrip("/")
        self._signer_internal_token = signer_internal_token or ""
        self._market_id = int(market_id)
        self._db_ping = db_ping
        self._client = client
        self._client_factory = client_factory
        self._venue_rest_path = venue_rest_path
        self._venue_market_data_path = venue_market_data_path
        self._signer_path = signer_path
        self._database_path = database_path

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"HealthProbeAdapter(market_id={self._market_id})"

    def recommended_path_groups(self) -> dict[str, str]:
        """The path-name -> group mapping matching THIS instance's configured names."""
        groups = {
            self._venue_rest_path: "venue",
            self._venue_market_data_path: "venue",
            self._signer_path: "signer",
        }
        if self._db_ping is not None:
            groups[self._database_path] = "database"
        return groups

    # ------------------------------------------------------------------ port
    def probe(self, now: float) -> Mapping[str, HealthObservation]:
        """Probe every configured path; never raise, never report a failure healthy."""
        checks = [
            _ProbeCheck(self._venue_rest_path, self._check_venue_rest),
            _ProbeCheck(self._venue_market_data_path, self._check_venue_market_data),
            _ProbeCheck(self._signer_path, self._check_signer),
        ]
        if self._db_ping is not None:
            checks.append(_ProbeCheck(self._database_path, self._check_database))

        observations: dict[str, HealthObservation] = {}
        for check in checks:
            try:
                observations[check.path] = check.run()
            except Exception:
                # A sub-check that itself raised is an unhealthy path, never a crash.
                observations[check.path] = HealthObservation(healthy=False, critical=False)
        return observations

    # -------------------------------------------------------------- checks
    def _check_venue_rest(self) -> HealthObservation:
        """Venue REST reachability via ``GET /api/v1/orderBooks``."""
        body = self._venue_get(_PATH_ORDER_BOOKS)
        healthy = body is not None
        return HealthObservation(healthy=healthy, critical=False)

    def _check_venue_market_data(self) -> HealthObservation:
        """Venue market data via ``GET /api/v1/orderBookOrders`` (two-sided book)."""
        body = self._venue_get(
            _PATH_ORDER_BOOK_ORDERS,
            params={"market_id": self._market_id, "limit": 1},
        )
        if body is None:
            return HealthObservation(healthy=False, critical=False)
        healthy = bool(body.get("asks")) and bool(body.get("bids"))
        return HealthObservation(healthy=healthy, critical=False)

    def _check_signer(self) -> HealthObservation:
        """Signer ``/readiness`` (unauthenticated). See the class ``critical`` rule."""
        url = self._signer_base_url + _SIGNER_READINESS_PATH
        try:
            with self._http() as client:
                response = client.get(url)
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPError):
            # Ordinary unavailability — unhealthy, NOT critical.
            return HealthObservation(healthy=False, critical=False)

        status = response.status_code
        if status in (401, 403):
            # A credential rejection from the signer is an integrity/credential
            # incident -> critical fail-closed.
            return HealthObservation(healthy=False, critical=True)
        if status < 200 or status >= 300:
            return HealthObservation(healthy=False, critical=False)

        try:
            data = response.json()
        except Exception:
            return HealthObservation(healthy=False, critical=False)
        if not isinstance(data, dict):
            return HealthObservation(healthy=False, critical=False)

        reason = str(data.get("reason") or "").lower()
        if any(marker in reason for marker in _CRITICAL_READINESS_MARKERS):
            # The signer is reporting a custody/credential integrity failure.
            return HealthObservation(healthy=False, critical=True)

        ready = data.get("ready") is True
        # ready=false for ordinary reasons (submission disabled / facts unverified /
        # environment unarmed) is unhealthy but NOT critical.
        return HealthObservation(healthy=ready, critical=False)

    def _check_database(self) -> HealthObservation:
        """The injected DB ping; unhealthy (non-critical) on falsy/raising."""
        assert self._db_ping is not None  # only registered when provided
        result = self._db_ping()
        healthy = bool(result) if result is not None else True
        return HealthObservation(healthy=healthy, critical=False)

    # -------------------------------------------------------------- internals
    def _venue_get(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """GET a venue endpoint; ``None`` on any failure (unhealthy signal)."""
        url = self._venue_base_url + path
        try:
            with self._http() as client:
                response = client.get(url, params=params)
        except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPError):
            return None
        if response.status_code < 200 or response.status_code >= 300:
            return None
        try:
            body = response.json()
        except Exception:
            return None
        if not isinstance(body, dict):
            return None
        code = body.get("code")
        if code is not None and int(code) != 200:
            return None
        return body

    @contextmanager
    def _http(self) -> Iterator[httpx.Client]:
        if self._client is not None:
            yield self._client
            return
        if self._client_factory is not None:
            client = self._client_factory()
            try:
                yield client
            finally:
                client.close()
            return
        raise RuntimeError("health-probe transport not configured")


# --------------------------------------------------------------------------- #
# Factory functions -- the wiring contract the entrypoint depends on.
#
# The entrypoint constructs adapters ONLY through these, so the concrete
# constructor shapes stay an implementation detail. Each factory owns a live
# httpx transport; nothing here reads the environment or opens a socket at
# import time.
# --------------------------------------------------------------------------- #
def _monotonic_fencing_token_provider() -> Callable[[], int]:
    """A positive, monotonically non-decreasing fencing token source.

    The isolated signer requires ``fencing_token > 0`` and treats a higher token
    as newer. Epoch milliseconds satisfy both: always positive, and a later
    emergency attempt always presents a strictly higher token than an earlier
    one, so a stale in-flight attempt can never out-rank a newer one.
    """
    return lambda: int(time.time() * 1000)


def build_signer_control(
    *,
    base_url: str,
    internal_token: str,
    account_index: int,
    market_index: int,
    api_key_index: int,
    environment: str,
    request_ttl_ms: int = 15000,
) -> SignerControlAdapter:
    """Build the signer-control adapter (internal token over private networking).

    Deliberately NOT mTLS: the isolated signer authenticates with the shared
    ``x-internal-token`` over Railway private networking and has no public
    domain, exactly as ``apps/api`` reaches it. mTLS is the hardening step if
    the service ever moves to a GCP Confidential VM boundary.
    """
    return SignerControlAdapter(
        base_url=base_url,
        internal_token=internal_token,
        environment=environment,
        account_index=account_index,
        api_key_index=api_key_index,
        market_id=market_index,
        client_factory=lambda: httpx.Client(timeout=10.0),
        request_ttl_ms=request_ttl_ms,
        fencing_token_provider=_monotonic_fencing_token_provider(),
    )


def build_signer_auth_token_provider(
    *,
    base_url: str,
    internal_token: str,
    account_index: int,
    api_key_index: int,
    deadline_seconds: int = 600,
    refresh_margin_seconds: float = 60.0,
) -> SignerAuthTokenProvider:
    """Build the read-token provider (internal token over private networking).

    The controller holds no API private key, so the venue read credential is minted
    by the isolated signer's ``/v1/auth-token`` — reached exactly like the order
    dispatch path (shared ``x-internal-token``, Railway private networking).
    """
    return SignerAuthTokenProvider(
        base_url=base_url,
        internal_token=internal_token,
        account_index=account_index,
        api_key_index=api_key_index,
        client_factory=lambda: httpx.Client(timeout=10.0),
        deadline_seconds=deadline_seconds,
        refresh_margin_seconds=refresh_margin_seconds,
    )


def build_venue_reads(
    *,
    base_url: str,
    account_index: int,
    market_index: int,
    book_staleness_seconds: float = 10.0,
    auth_token_provider: SignerAuthTokenProvider | None = None,
) -> VenueReadAdapter:
    """Build the authoritative venue-read adapter (fail-closed on every error).

    ``auth_token_provider`` is optional: when supplied, account-private reads (e.g.
    ``accountActiveOrders``) carry the short-lived venue read token; when omitted the
    adapter behaves exactly as before (unauthenticated reads).
    """
    return VenueReadAdapter(
        base_url=base_url,
        account_index=account_index,
        market_id=market_index,
        client_factory=lambda: httpx.Client(timeout=10.0),
        book_staleness_seconds=book_staleness_seconds,
        auth_token_provider=auth_token_provider,
    )


def build_health_probe(
    *,
    signer_base_url: str,
    venue_base_url: str,
    market_index: int,
    signer_internal_token: str = "",
    monitoring_path: str = "monitor",
    db_ping: Callable[[], object] | None = None,
) -> HealthProbeAdapter:
    """Build the health probe.

    ``monitoring_path`` is accepted for symmetry with the controller's
    probe-failure fallback path, but it is NOT one of the probe's own paths: the
    controller owns that name and uses it only when ``probe()`` itself raises.
    The caller must therefore register BOTH this probe's paths (see
    :data:`RECOMMENDED_PATH_GROUPS`) and ``monitoring_path`` in the quorum's
    ``path_groups``, or the quorum will reject an unknown path.
    """
    return HealthProbeAdapter(
        venue_base_url=venue_base_url,
        signer_base_url=signer_base_url,
        signer_internal_token=signer_internal_token,
        market_id=market_index,
        db_ping=db_ping,
        client_factory=lambda: httpx.Client(timeout=10.0),
    )


def quorum_path_groups(monitoring_path: str = "monitor") -> dict[str, str]:
    """The quorum ``path_groups`` matching this module's probe, plus the
    controller's monitoring-path fallback.

    Venue-derived paths share one group so a single provider outage counts as
    ONE independent failure -- the quorum needs two independent groups before it
    starts the 45s window.
    """
    groups = dict(RECOMMENDED_PATH_GROUPS)
    groups[monitoring_path] = "monitor"
    return groups
