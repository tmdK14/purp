"""Read-only market-metadata provider for the non-submitting proposal path.

This module resolves public Lighter market metadata (identity + precision +
floors) needed to validate and normalize a runtime trade *proposal*. It has
**zero execution capability**: it never imports a signer, never instantiates a
signer client, never submits or signs anything, and reads only the public
``orderBookDetails`` endpoint (no auth token, no account, no api-key index).

Architecture (public source -> read-only adapter -> normalized ``MarketMeta``):

    Lighter public orderBookDetails
            |
    LighterReadGateway.get_market_snapshot()   (read_auth=None)
            |
    {market_id: MarketMeta}  (bounded-timeout fetch, TTL cache)
            |
    resolve(market_id, symbol) -> MarketMeta   (proposal validation / risk)

Fail-closed contract: an upstream timeout, transport error, malformed payload,
an unknown market, or a symbol/market_id mismatch all raise
``LiveApiError(EXTERNAL_GATE_BLOCKED)`` -- the same typed error the proposal
layer maps to ``409 MARKET_UNAVAILABLE`` -- so the pipeline never guesses a
tick/lot/precision value.
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Callable

import httpx

from app.config import settings as app_settings
from app.v1.live.errors import LiveApiError, LiveErrorCode

from .client import LighterReadClient
from .config import lighter_base_url
from .errors import LighterError
from .read_gateway import LighterReadGateway
from .types import MalformedMarketMeta, MarketMeta

#: Bounded per-request upstream timeout (seconds). Reads fail closed on expiry.
_FETCH_TIMEOUT_SECONDS = 5.0

#: Cache TTL (seconds). Market *precision* metadata (tick/lot/decimals) is very
#: stable, so a modest TTL keeps the hot path off the network while staying
#: fresh enough for validation. Volatile price/OI fields are never used here.
_CACHE_TTL_SECONDS = 300.0


def _run_coro(coro):
    """Run ``coro`` to completion on a dedicated event loop in a worker thread.

    The resolver is synchronous (it is called from a synchronous FastAPI route
    that runs in the threadpool), while the read gateway is async. Running the
    coroutine on a fresh loop in its own thread is safe regardless of whether an
    event loop is already running in the caller's thread, and avoids binding an
    ``httpx.AsyncClient`` to a loop that outlives the request.
    """
    result: dict = {}

    def _worker() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - re-raised in caller thread
            result["error"] = exc

    thread = threading.Thread(target=_worker, name="market-meta-fetch", daemon=True)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result["value"]


class ReadOnlyMarketMetaProvider:
    """Fetches and caches ``{market_id: MarketMeta}`` from a public venue read.

    Read-only by construction: it builds a ``LighterReadGateway`` with
    ``read_auth=None`` and only ever calls ``get_market_snapshot()`` (the public
    ``orderBookDetails`` read). No signer, account index, subaccount, api key,
    funding, or execution flag is required or referenced.
    """

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = _FETCH_TIMEOUT_SECONDS,
        cache_ttl_seconds: float = _CACHE_TTL_SECONDS,
        transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url
        self._timeout_seconds = timeout_seconds
        self._cache_ttl_seconds = cache_ttl_seconds
        # Test seam only: a MockTransport lets tests exercise parsing/fail-closed
        # behavior with no network. In production this stays ``None`` -> the real
        # (public, unauthenticated) transport is used.
        self._transport = transport
        self._lock = threading.Lock()
        self._cache: dict[int, MarketMeta] | None = None
        self._loaded_at: float = 0.0

    async def _fetch(self) -> dict[int, MarketMeta]:
        timeout = httpx.Timeout(self._timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as http:
            client = LighterReadClient(base_url=self._base_url, http=http)
            gateway = LighterReadGateway(client=client, read_auth=None)
            snapshot = await gateway.get_market_snapshot()
        # Re-index the public {symbol: MarketMeta} snapshot by market_id.
        return {meta.market_id: meta for meta in snapshot.values()}

    def _load(self) -> dict[int, MarketMeta]:
        now = time.monotonic()
        with self._lock:
            fresh = (
                self._cache is not None
                and (now - self._loaded_at) < self._cache_ttl_seconds
            )
            if fresh:
                return self._cache  # type: ignore[return-value]
            # Fetch outside is unnecessary; contention is rare and bounded by the
            # timeout. Keep the fetch inside the lock so a burst coalesces to one
            # upstream call.
            markets = _run_coro(self._fetch())
            self._cache = markets
            self._loaded_at = now
            return markets

    def resolve(self, market_id: int, symbol: str) -> MarketMeta:
        """Return the ``MarketMeta`` for ``market_id``; fail closed otherwise.

        Raises ``LiveApiError(EXTERNAL_GATE_BLOCKED)`` on an unavailable venue
        read, a malformed payload, an unknown market, or a symbol/market_id
        mismatch. Never fabricates precision.
        """
        try:
            markets = self._load()
        except (LighterError, MalformedMarketMeta) as exc:
            raise LiveApiError(
                LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                "market metadata is temporarily unavailable",
            ) from exc
        except Exception as exc:  # noqa: BLE001 - any read failure fails closed
            raise LiveApiError(
                LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                "market metadata source is unavailable",
            ) from exc

        meta = markets.get(market_id)
        if meta is None:
            raise LiveApiError(
                LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                f"market {market_id} is not available",
            )
        # The client supplies both market_id and symbol; reject a mismatch rather
        # than trust the caller's symbol against the authoritative venue record.
        if symbol and meta.symbol.upper() != symbol.upper():
            raise LiveApiError(
                LiveErrorCode.EXTERNAL_GATE_BLOCKED,
                "market symbol does not match the venue record",
            )
        return meta


def _select_base_url() -> str:
    """Choose the public read base URL from configuration (fail closed).

    Prefers an explicit mainnet API URL when running the mainnet data
    environment; otherwise derives it from the venue environment. An unknown
    environment raises ``ValueError`` (fail closed) rather than defaulting.
    """
    environment = app_settings.lighter_environment
    mainnet_url = getattr(app_settings, "mainnet_api_url", "") or ""
    if environment == "mainnet" and mainnet_url:
        return mainnet_url.rstrip("/")
    return lighter_base_url(environment)


_provider_lock = threading.Lock()
_provider: ReadOnlyMarketMetaProvider | None = None
_provider_base_url: str | None = None


def _get_provider() -> ReadOnlyMarketMetaProvider:
    global _provider, _provider_base_url
    base_url = _select_base_url()
    with _provider_lock:
        if _provider is None or _provider_base_url != base_url:
            _provider = ReadOnlyMarketMetaProvider(base_url=base_url)
            _provider_base_url = base_url
        return _provider


def provide_runtime_market_meta_resolver() -> Callable[[int, str], MarketMeta]:
    """FastAPI dependency: a read-only ``(market_id, symbol) -> MarketMeta``.

    This is the non-executing proposal path's resolver. It is deliberately
    separate from the live-execution route's fail-closed default so the public
    metadata capability stays useful even if execution code is absent, and so
    wiring it never touches the signer/execution subsystem.
    """
    return _get_provider().resolve
