"""Venue-signer: the ONLY code that touches the Lighter signing SDK (Plan 3 §7).

It exposes exactly three operations — create limit-IOC order, cancel order,
cancel all orders — and, for each, signs and submits INSIDE this boundary,
returning only a sanitized :class:`VenueSubmitReceipt`. The signed transaction
and the unwrapped key never leave. The forbidden fund-moving / credential /
account-mutating SDK methods are never referenced (a source-level release gate
in the tests proves their absence), so a withdrawal or transfer cannot be
produced even by a bug in a caller.

``client_factory`` is injected so tests supply a fake; production passes a
factory that constructs ``lighter.SignerClient`` from the unwrapped key inside a
short-lived signer process.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from purp_trading_core.canonical import CanonicalCancelPayload, CanonicalOrderPayload

# Lighter constants (contract §4/§5).
_ORDER_TYPE_LIMIT = 0
_TIF_IOC = 0


@dataclass(frozen=True, slots=True)
class VenueSubmitReceipt:
    """Sanitized submission outcome. No signed tx or key material."""

    accepted: bool
    venue_tx_hash: str | None
    venue_order_index: int | None
    client_order_index: int | None
    reject_code: int | None


class VenueSigner:
    def __init__(
        self,
        *,
        client_factory: Callable[..., object],
        base_url: str,
        chain_id: int,
    ) -> None:
        self._factory = client_factory
        self._base_url = base_url
        self._chain_id = chain_id

    def _client(self, *, unwrapped_key: str, account_index: int, api_key_index: int):
        # Production factory constructs lighter.SignerClient(url, account_index,
        # api_private_keys={api_key_index: unwrapped_key}) inside the short-lived
        # signer process. The key is used here and dropped when the process exits.
        return self._factory(
            url=self._base_url,
            account_index=account_index,
            api_private_keys={api_key_index: unwrapped_key},
            chain_id=self._chain_id,
        )

    async def submit_create_limit_ioc(
        self, *, unwrapped_key: str, payload: CanonicalOrderPayload
    ) -> VenueSubmitReceipt:
        if payload.order_type != _ORDER_TYPE_LIMIT or payload.time_in_force != _TIF_IOC:
            raise ValueError("only LIMIT+IOC orders may be submitted")
        client = self._client(
            unwrapped_key=unwrapped_key,
            account_index=payload.account_index,
            api_key_index=payload.api_key_index,
        )
        # create_order signs AND submits inside the SDK; the signed blob never
        # surfaces here.
        response = await client.create_order(
            market_index=payload.market_id,
            client_order_index=payload.client_order_index,
            base_amount=payload.base_amount_ticks,
            price=payload.price_ticks,
            is_ask=payload.is_ask,
            order_type=_ORDER_TYPE_LIMIT,
            time_in_force=_TIF_IOC,
            reduce_only=payload.reduce_only,
            order_expiry=payload.order_expiry_ms,
            api_key_index=payload.api_key_index,
            nonce=payload.nonce,
            integrator_account_index=payload.integrator_account_index,
            integrator_taker_fee=payload.integrator_taker_fee,
            integrator_maker_fee=payload.integrator_maker_fee,
        )
        return _receipt(response, client_order_index=payload.client_order_index)

    async def submit_cancel(
        self, *, unwrapped_key: str = "", payload: CanonicalCancelPayload
    ) -> VenueSubmitReceipt:
        client = self._client(
            unwrapped_key=unwrapped_key,
            account_index=payload.account_index,
            api_key_index=payload.api_key_index,
        )
        response = await client.cancel_order(
            market_index=payload.market_id,
            order_index=payload.order_index,
            nonce=payload.nonce,
            api_key_index=payload.api_key_index,
        )
        return _receipt(response, client_order_index=payload.client_order_index)

    async def submit_cancel_all(
        self,
        *,
        unwrapped_key: str = "",
        account_index: int,
        api_key_index: int,
        market_id: int | None,
        nonce: int,
        client=None,
    ) -> VenueSubmitReceipt:
        client = client or self._client(
            unwrapped_key=unwrapped_key,
            account_index=account_index,
            api_key_index=api_key_index,
        )
        response = await client.cancel_all_orders(
            market_index=market_id,
            api_key_index=api_key_index,
            nonce=nonce,
        )
        return _receipt(response, client_order_index=None)


def _receipt(response: dict, *, client_order_index: int | None) -> VenueSubmitReceipt:
    code = response.get("code")
    if code is not None and code != 200:
        return VenueSubmitReceipt(
            accepted=False, venue_tx_hash=None, venue_order_index=None,
            client_order_index=client_order_index, reject_code=int(code),
        )
    return VenueSubmitReceipt(
        accepted=True,
        venue_tx_hash=response.get("tx_hash"),
        venue_order_index=response.get("order_index"),
        client_order_index=client_order_index,
        reject_code=None,
    )
