"""Robinhood-Lighter MAINNET read-only adapter (Plan 7, Phase 1).

Extends the existing read path (``LighterReadClient``) — it does NOT duplicate a
client. Every method is READ-ONLY; the adapter exposes no mutation, signing, or
submission surface. Responses are labelled ``PRODUCTION`` and stamped with a
freshness timestamp. All I/O uses finite timeouts (enforced by the injected
``httpx.AsyncClient``) and bounded retries with jitter on transient failures.

Fail-closed invariants:
  * base URL must be the verified mainnet host (``https://api.rh.lighter.xyz``);
    a testnet/staging URL raises at construction — **no testnet fallback**.
  * only endpoints pinned in :mod:`mainnet_facts` are called — **no guessing**.
  * the signing-domain chain id (466324) is recorded for labelling but is never
    used to sign or mutate anything here.

Collateral note: this venue's collateral asset is **USDG** (asset_id 3), despite
the SDK's misleading ``ASSET_ID_USDC`` constant name.
"""
from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .client import LighterReadClient
from .errors import LighterRateLimited, LighterTemporaryOutage
from . import mainnet_facts as facts

_ENVIRONMENT_LABEL = "PRODUCTION"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class MainnetRead:
    """A read-only response labelled with its environment + freshness."""

    environment: str
    retrieved_at: str
    endpoint: str
    signing_domain_chain_id: int
    data: Any


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded retry with exponential backoff + jitter."""

    attempts: int = 3
    base_delay_s: float = 0.2
    max_delay_s: float = 2.0
    jitter_s: float = 0.1

    def delay_for(self, attempt: int) -> float:
        backoff = min(self.base_delay_s * (2 ** attempt), self.max_delay_s)
        return backoff + random.uniform(0.0, self.jitter_s)


class MainnetReadAdapter:
    """Typed, read-only reads against the RH-Lighter mainnet."""

    def __init__(
        self,
        *,
        client: LighterReadClient,
        base_url: str = facts.MAINNET_API_URL,
        retry: RetryPolicy | None = None,
        sleep=asyncio.sleep,
    ) -> None:
        low = (base_url or "").lower()
        if "testnet" in low or "rh-testnet" in low or "staging" in low:
            raise ValueError(
                f"mainnet adapter refuses a testnet/staging base URL: {base_url!r} "
                "(no testnet fallback is permitted)"
            )
        if base_url != facts.MAINNET_API_URL:
            raise ValueError(
                f"mainnet adapter base URL must be {facts.MAINNET_API_URL!r}, "
                f"got {base_url!r}"
            )
        self._client = client
        self._retry = retry or RetryPolicy()
        self._sleep = sleep

    # -- transport with bounded retry + jitter --------------------------------
    async def _get(self, path: str, *, params: dict[str, Any] | None = None,
                   api_prefix: bool = True) -> dict:
        last: Exception | None = None
        for attempt in range(self._retry.attempts):
            try:
                return await self._client.get(
                    path, params=params, api_prefix=api_prefix
                )
            except LighterRateLimited as exc:
                last = exc
                delay = exc.retry_after if exc.retry_after is not None else \
                    self._retry.delay_for(attempt)
                if attempt + 1 < self._retry.attempts:
                    await self._sleep(delay)
            except LighterTemporaryOutage as exc:
                last = exc
                if attempt + 1 < self._retry.attempts:
                    await self._sleep(self._retry.delay_for(attempt))
            # LighterMalformedResponse / LighterAuthError / LighterBusinessError
            # are NOT retried — they are deterministic and re-raise immediately.
        assert last is not None
        raise last

    def _label(self, endpoint: str, data: Any) -> MainnetRead:
        return MainnetRead(
            environment=_ENVIRONMENT_LABEL,
            retrieved_at=_utc_now_iso(),
            endpoint=endpoint,
            signing_domain_chain_id=facts.SIGNING_DOMAIN_CHAIN_ID,
            data=data,
        )

    # -- public reads (no auth required on this venue) ------------------------
    async def exchange_metadata(self) -> MainnetRead:
        body = await self._get("info", api_prefix=False)
        return self._label("info", body)

    async def market_list(self) -> MainnetRead:
        body = await self._get("orderBooks")
        return self._label("orderBooks", body.get("order_books", []))

    async def order_book(self, *, market_id: int, limit: int = 50) -> MainnetRead:
        body = await self._get(
            "orderBookOrders", params={"market_id": market_id, "limit": limit}
        )
        return self._label("orderBookOrders", body)

    async def recent_trades(self, *, market_id: int, limit: int = 50) -> MainnetRead:
        body = await self._get(
            "recentTrades", params={"market_id": market_id, "limit": limit}
        )
        return self._label("recentTrades", body.get("trades", []))

    async def funding_rates(self) -> MainnetRead:
        # Verified hyphenated route; camelCase `fundingRates` returns empty.
        body = await self._get("funding-rates")
        return self._label("funding-rates", body.get("funding_rates", []))

    async def exchange_stats(self) -> MainnetRead:
        body = await self._get("exchangeStats")
        return self._label("exchangeStats", body)

    async def account_by_l1_address(self, *, l1_address: str) -> MainnetRead:
        body = await self._get(
            "accountsByL1Address", params={"l1_address": l1_address}
        )
        return self._label("accountsByL1Address", body)

    async def account_details(self, *, account_index: int) -> MainnetRead:
        body = await self._get(
            "account", params={"by": "index", "value": account_index}
        )
        return self._label("account", body)

    async def balances(self, *, account_index: int) -> MainnetRead:
        """Balances come from the account object (no standalone /balances route)."""
        body = await self._get(
            "account", params={"by": "index", "value": account_index}
        )
        accounts = body.get("accounts") or []
        first = accounts[0] if accounts else {}
        data = {
            "collateral": first.get("collateral"),
            "available_balance": first.get("available_balance"),
            "collateral_asset": facts.COLLATERAL_ASSET_SYMBOL,  # USDG, not USDC
        }
        return self._label("account.balances", data)

    async def positions(self, *, account_index: int) -> MainnetRead:
        """Positions come from the account object (no standalone /positions route)."""
        body = await self._get(
            "account", params={"by": "index", "value": account_index}
        )
        accounts = body.get("accounts") or []
        first = accounts[0] if accounts else {}
        return self._label("account.positions", first.get("positions", []))

    async def open_orders(self, *, account_index: int) -> MainnetRead:
        body = await self._get(
            "accountActiveOrders", params={"by": "index", "value": account_index}
        )
        return self._label("accountActiveOrders", body.get("orders", []))

    async def order_history(self, *, account_index: int) -> MainnetRead:
        body = await self._get(
            "accountInactiveOrders", params={"by": "index", "value": account_index}
        )
        return self._label("accountInactiveOrders", body.get("orders", []))

    async def fills(self, *, account_index: int) -> MainnetRead:
        body = await self._get(
            "trades", params={"by": "index", "value": account_index}
        )
        return self._label("trades", body.get("trades", []))

    async def api_key_status(self, *, account_index: int, api_key_index: int) -> MainnetRead:
        body = await self._get(
            "apikeys",
            params={"account_index": account_index, "api_key_index": api_key_index},
        )
        return self._label("apikeys", body.get("api_keys", []))


def build_mainnet_read_adapter(settings, http) -> MainnetReadAdapter:
    """Factory: only constructs a mainnet adapter for a production/mainnet
    deployment. Fail closed otherwise (no testnet fallback)."""
    if settings.environment != "production" or settings.lighter_environment != "mainnet":
        raise RuntimeError(
            "mainnet read adapter requires environment=production and "
            "lighter_environment=mainnet (fail closed)."
        )
    base = settings.mainnet_api_url or facts.MAINNET_API_URL
    client = LighterReadClient(base_url=base, http=http)
    return MainnetReadAdapter(client=client, base_url=base)


__all__ = [
    "MainnetReadAdapter", "MainnetRead", "RetryPolicy",
    "build_mainnet_read_adapter",
]
