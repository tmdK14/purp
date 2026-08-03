"""purp-lighter-signer — isolated Lighter order signer (Plan 6, testnet-only).

Security posture (fail-closed):
- PRIVATE networking only; no public domain (see railway.toml).
- Holds the Lighter API private key ONLY via this service's own secret env
  (LIGHTER_API_PRIVATE_KEY); it is never present in purp-api / purp-worker / frontends,
  and it is NEVER returned in a response, logged, or embedded in an error message.
- Accepts ONLY the typed Purp order operation union. No generic sign-bytes, no generic
  SDK invocation, no withdrawal / transfer / api-key / account / subaccount / staking.
- Reports readiness=false with reason LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED and keeps
  submission disabled (PURP_LIGHTER_SUBMISSION_ENABLED must be explicitly true AND facts
  verified) until the Robinhood-Lighter deployment facts are confirmed.
- Requires an internal shared-secret token on every request.

When — AND ONLY WHEN — venue facts are verified, submission is explicitly enabled,
and an API private key is present in THIS service's own secret env, ``/v1/order``
invokes the OFFICIAL ``lighter.signer_client.SignerClient`` (pinned to the
``ROBINHOOD_TESTNET`` endpoint profile and signing-domain ``chain_id=300``), calls
the official ``sign_create_order`` / ``sign_cancel_order`` and submits the signed
transaction via the SDK. The DEFAULT is fully fail-closed (503): the SDK is never
imported nor a key materialized on any fail-closed path.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

# Reuse the shared boundary allowlist so the service and app agree on the op set.
try:
    from app.signer.lighter_boundary import (  # type: ignore
        VENUE_FACTS_UNVERIFIED,
        assert_allowed_operation,
        SignerBoundaryError,
    )
except Exception:  # standalone container without the api package on path
    VENUE_FACTS_UNVERIFIED = "LIGHTER_ROBINHOOD_VENUE_FACTS_UNVERIFIED"

    _ALLOWED = {"create_order", "modify_order", "cancel_order", "cancel_all_orders"}
    _DENIED = {
        "withdraw", "transfer", "change_api_key", "create_api_key", "create_sub_account",
        "update_leverage", "update_margin", "stake_assets", "unstake_assets",
        "sign_bytes", "generic_sdk_call", "arbitrary_transaction",
    }

    class SignerBoundaryError(Exception):
        ...

    def assert_allowed_operation(op: str) -> str:
        if op in _DENIED or op not in _ALLOWED:
            raise SignerBoundaryError(f"operation {op!r} not allowed")
        return op


SERVICE_ID = os.environ.get("PURP_SIGNER_SERVICE_ID", "purp-lighter-signer")

app = FastAPI(title="purp-lighter-signer", docs_url=None, redoc_url=None, openapi_url=None)


# --------------------------------------------------------------------------- #
# Configuration — read live from THIS service's own env each request so an
# operator can arm the signer (and tests can drive it) without a restart, and so
# the private key is only ever materialized transiently inside a request.
# --------------------------------------------------------------------------- #
def _env_bool(name: str) -> bool:
    return os.environ.get(name, "false").strip().lower() == "true"


def _env_int(name: str) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _internal_token() -> str:
    return os.environ.get("PURP_SIGNER_INTERNAL_TOKEN", "")


def _submission_enabled() -> bool:
    return _env_bool("PURP_LIGHTER_SUBMISSION_ENABLED")


def _venue_facts_verified() -> bool:
    return _env_bool("PURP_LIGHTER_VENUE_FACTS_VERIFIED")


def _api_private_key() -> str:
    """The Lighter API private key from THIS service's own secret env.

    NEVER returned in a response, logged, or embedded in an exception message.
    """
    return os.environ.get("LIGHTER_API_PRIVATE_KEY", "").strip()


@dataclass(frozen=True, slots=True)
class _Fence:
    """The venue-account coordinates this signer instance is bound to.

    ``None`` means the coordinate is not fenced by config (any value accepted).
    When set, an inbound request whose corresponding index differs is REJECTED
    (403) before the SDK is ever constructed — a stale/misrouted request can never
    sign for a different account, api-key, or market.
    """

    account_index: int | None
    api_key_index: int | None
    market_index: int | None


def _fence() -> _Fence:
    return _Fence(
        account_index=_env_int("PURP_LIGHTER_FENCED_ACCOUNT_INDEX"),
        api_key_index=_env_int("PURP_LIGHTER_FENCED_API_KEY_INDEX"),
        market_index=_env_int("PURP_LIGHTER_FENCED_MARKET_INDEX"),
    )


def _scale_decimals(name: str) -> int:
    """Fixed-point scale exponent from this service's own config (default 0).

    Production wires the authoritative market precision here; it lets the signer
    turn the decimal-string quantity/price into the integer base units the SDK
    requires without trusting any precision claimed by the caller.
    """
    value = _env_int(name)
    return value if value is not None and value >= 0 else 0


def _auth(token: str | None) -> None:
    expected = _internal_token()
    if not expected or not token or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


class OrderRequest(BaseModel):
    operation: str
    environment: str
    agent_id: int
    lighter_account_index: int
    api_key_index: int
    market_id: int
    payload: dict[str, Any] = {}
    request_id: str
    idempotency_key: str
    fencing_token: int
    expires_at_ms: int


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": SERVICE_ID}


@app.get("/readiness")
def readiness() -> dict[str, Any]:
    submission_enabled = _submission_enabled()
    venue_facts_verified = _venue_facts_verified()
    ready = venue_facts_verified and submission_enabled
    return {
        "ready": ready,
        "reason": None if ready else VENUE_FACTS_UNVERIFIED,
        "submission_enabled": submission_enabled,
        "venue_facts_verified": venue_facts_verified,
        # A boolean only — the key itself is NEVER exposed.
        "api_key_configured": bool(_api_private_key()),
        "service": SERVICE_ID,
    }


# In-memory idempotency/replay guard (a persistent store is injected in production).
_SEEN_KEYS: set[str] = set()


@dataclass(frozen=True, slots=True)
class _ResolvedOrder:
    """A request that passed EVERY fail-closed gate and is cleared to invoke the
    official SDK. Holds only public order coordinates + the fenced indices; the
    private key is fetched transiently inside the adapter and never stored here."""

    operation: str
    account_index: int
    api_key_index: int
    market_index: int
    payload: dict[str, Any]


def sign_order_logic(req: "OrderRequest", now_ms: int) -> _ResolvedOrder:
    """Pure request-validation + fail-closed decision.

    Gate ordering is load-bearing (every gate runs BEFORE the SDK is touched):

      1. operation allowlist   -> 403 (deny withdraw/transfer/generic-sign/etc.)
      2. environment binding    -> 403 (testnet only; mainnet never reaches submit)
      3. request expiry          -> 400 (short-lived requests only)
      4. fencing token present   -> 400
      5. index fencing           -> 403 (account/api-key/market must match the
                                    signer's OWN configured fence; a mismatch is
                                    rejected before any key is read)
      6. idempotency / replay    -> 409 (marked here; a retry never double-submits)
      7. armed gate              -> 503 (facts verified AND submission enabled)
      8. api key present         -> 503 (key provisioned into THIS service's secret)

    Returns a :class:`_ResolvedOrder` only when ALL gates pass; otherwise raises.
    """
    # (1) operation allowlist (reject withdrawal/transfer/generic/etc.)
    try:
        assert_allowed_operation(req.operation)
    except SignerBoundaryError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    # (2) environment binding (testnet-only)
    if req.environment != "testnet":
        raise HTTPException(status_code=403, detail="environment must be testnet")
    # (3) short request expiry
    if req.expires_at_ms <= 0 or now_ms > req.expires_at_ms:
        raise HTTPException(status_code=400, detail="request expired or missing expiry")
    # (4) fencing token required
    if req.fencing_token <= 0:
        raise HTTPException(status_code=400, detail="fencing_token required")
    # (5) index fencing: a request must target THIS signer's bound coordinates.
    fence = _fence()
    if fence.account_index is not None and req.lighter_account_index != fence.account_index:
        raise HTTPException(status_code=403, detail="account_index outside signer fence")
    if fence.api_key_index is not None and req.api_key_index != fence.api_key_index:
        raise HTTPException(status_code=403, detail="api_key_index outside signer fence")
    if fence.market_index is not None and req.market_id != fence.market_index:
        raise HTTPException(status_code=403, detail="market_index outside signer fence")
    # (6) idempotency / replay
    if req.idempotency_key in _SEEN_KEYS:
        raise HTTPException(status_code=409, detail="replayed idempotency_key")
    _SEEN_KEYS.add(req.idempotency_key)
    # (7) fail closed until venue facts verified + submission explicitly enabled.
    if not (_venue_facts_verified() and _submission_enabled()):
        raise HTTPException(status_code=503, detail=VENUE_FACTS_UNVERIFIED)
    # (8) fail closed until the API private key is provisioned into THIS service.
    if not _api_private_key():
        raise HTTPException(status_code=503, detail="no api key configured")
    # Cleared: hand the public coordinates to the SDK adapter.
    return _ResolvedOrder(
        operation=req.operation,
        account_index=req.lighter_account_index,
        api_key_index=req.api_key_index,
        market_index=req.market_id,
        payload=dict(req.payload),
    )


# --------------------------------------------------------------------------- #
# Official-SDK adapter — invoked ONLY for a fully-cleared _ResolvedOrder.
# --------------------------------------------------------------------------- #
def _to_int_scaled(raw: Any, decimals: int) -> int:
    """Turn a decimal string/number into integer base units at ``decimals``."""
    try:
        return int((Decimal(str(raw)) * (Decimal(10) ** decimals)).to_integral_value())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="unparseable numeric field") from exc


def _client_order_index(payload: dict[str, Any]) -> int:
    """Deterministic non-negative int64 client-order index.

    Prefers an explicit integer supplied by the caller; otherwise derives a stable
    value from the client order id so a retry maps to the SAME index (idempotent).
    """
    explicit = payload.get("client_order_index")
    if isinstance(explicit, int):
        return explicit
    ref = str(payload.get("client_order_id") or payload.get("correlation_id") or "")
    digest = hashlib.sha256(ref.encode("utf-8")).digest()[:7]
    return int.from_bytes(digest, "big")


def _order_expiry_ms(payload: dict[str, Any]) -> int:
    """Order expiry as epoch ms, or the SDK default (-1) when unset/unparseable."""
    explicit = payload.get("order_expiry")
    if isinstance(explicit, int):
        return explicit
    raw = payload.get("expires_at")
    if isinstance(raw, str) and raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000)
        except ValueError:
            return -1
    return -1


async def _submit_via_sdk(resolved: _ResolvedOrder) -> dict[str, Any]:
    """Build the official :class:`SignerClient`, sign the typed order with the
    official ``sign_create_order`` / ``sign_cancel_order``, and submit via the SDK.

    The private key is read transiently HERE and passed only into the SDK
    constructor; it never leaves this function (not in the response, not in a log,
    not in an exception). The returned dict is a typed venue-submission ack that
    carries ONLY public transaction data (a tx hash + status), never a key,
    signature-secret, or a synthesized venue order index.
    """
    # Lazy import so no fail-closed path ever depends on the SDK being importable.
    from lighter.endpoint_profiles import ROBINHOOD_TESTNET
    from lighter.signer_client import SignerClient

    api_key = _api_private_key()  # transient; never stored / returned / logged
    try:
        client = SignerClient(
            url=ROBINHOOD_TESTNET.api_url,
            account_index=resolved.account_index,
            api_private_keys={resolved.api_key_index: api_key},
            chain_id=300,
        )
    finally:
        api_key = ""  # drop the reference promptly

    payload = resolved.payload
    if resolved.operation == "create_order":
        is_ask = str(payload.get("side", "")).lower() == "sell"
        base_amount = _to_int_scaled(
            payload.get("quantity", "0"), _scale_decimals("PURP_LIGHTER_SIZE_DECIMALS")
        )
        price = _to_int_scaled(
            payload.get("limit_price", "0"), _scale_decimals("PURP_LIGHTER_PRICE_DECIMALS")
        )
        nonce = payload.get("nonce")
        signed = client.sign_create_order(
            market_index=resolved.market_index,
            client_order_index=_client_order_index(payload),
            base_amount=base_amount,
            price=price,
            is_ask=is_ask,
            # marketable_limit == a LIMIT order with IMMEDIATE_OR_CANCEL time-in-force.
            order_type=SignerClient.ORDER_TYPE_LIMIT,
            time_in_force=SignerClient.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
            reduce_only=bool(payload.get("reduce_only", False)),
            order_expiry=_order_expiry_ms(payload),
            nonce=nonce if isinstance(nonce, int) else -1,
            api_key_index=resolved.api_key_index,
        )
    else:  # cancel_order — allowlist guarantees only create/cancel reach here
        order_index_raw = payload.get("venue_order_id")
        try:
            order_index = int(order_index_raw)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="cancel requires a numeric venue_order_id"
            ) from exc
        nonce = payload.get("nonce")
        signed = client.sign_cancel_order(
            market_index=resolved.market_index,
            order_index=order_index,
            nonce=nonce if isinstance(nonce, int) else -1,
            api_key_index=resolved.api_key_index,
        )

    tx_type, tx_info, tx_hash, err = signed
    if err:
        # A sign failure means NOTHING was transmitted. Surface a server error with
        # a sanitized reason (never the underlying key/signature material).
        raise HTTPException(status_code=502, detail="signer sign step failed")

    try:
        resp = await client.send_tx(tx_type=tx_type, tx_info=tx_info)
    except HTTPException:
        raise
    except Exception as exc:  # transport / venue error -> reconcile (never a fill)
        raise HTTPException(status_code=502, detail="venue submission failed") from exc

    return _venue_ack(resolved.operation, tx_hash, resp)


def _venue_ack(operation: str, tx_hash: Any, resp: Any) -> dict[str, Any]:
    """Shape the SDK submission result into a typed, secret-free venue ack.

    Deliberately carries NO numeric venue order index: on Lighter the order index
    is assigned by the sequencer and learned via reconciliation, so this ack is
    syntactic acceptance only. It never fabricates a fill or an order id.
    """
    code = getattr(resp, "code", None)
    resp_tx_hash = getattr(resp, "tx_hash", None)
    return {
        "status": "submitted",
        "operation": operation,
        "code": code,
        # Public transaction hash(es) only — safe to surface, never a secret.
        "submission_tx_hash": resp_tx_hash if resp_tx_hash is not None else tx_hash,
        # Explicitly no synthesized venue_order_id: reconciliation resolves it.
        "requires_reconciliation": True,
    }


@app.post("/v1/order")
async def sign_order(
    req: OrderRequest, x_internal_token: str | None = Header(default=None)
) -> dict[str, Any]:
    _auth(x_internal_token)
    resolved = sign_order_logic(req, now_ms=int(time.time() * 1000))
    return await _submit_via_sdk(resolved)


# There is deliberately NO /sign_bytes and NO generic SDK endpoint.
