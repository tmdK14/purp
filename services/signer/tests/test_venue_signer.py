"""Venue-signer SDK allowlist + sign-and-submit-inside-boundary (Plan 3 §7).

The wrapper constructs the Lighter signer, signs, and submits INSIDE the
boundary, returning only a sanitized receipt (never the signed tx). It may call
only the create-limit-IOC / cancel / cancel-all methods; a source-level release
gate proves the forbidden sign_* methods never appear.
"""
from __future__ import annotations

import asyncio
import pathlib
import re

import pytest

from app.venue_signer import VenueSigner, VenueSubmitReceipt
from purp_trading_core.canonical import CanonicalCancelPayload, CanonicalOrderPayload


class FakeSignerClient:
    """Stands in for lighter.SignerClient. Records calls; returns fake receipts.

    Deliberately also exposes the forbidden methods so a test can prove the
    wrapper never calls them.
    """

    def __init__(self, **kwargs):
        self.calls: list[str] = []
        self.kwargs = kwargs

    async def create_order(self, **kw):
        self.calls.append("create_order")
        return {"code": 200, "tx_hash": "0xabc", "order_index": 500001}

    async def cancel_order(self, **kw):
        self.calls.append("cancel_order")
        return {"code": 200, "tx_hash": "0xdef"}

    async def cancel_all_orders(self, **kw):
        self.calls.append("cancel_all_orders")
        return {"code": 200, "tx_hash": "0xfff"}

    # Forbidden — must never be invoked by the wrapper.
    async def sign_withdraw(self, **kw):
        self.calls.append("sign_withdraw")

    async def sign_transfer(self, **kw):
        self.calls.append("sign_transfer")


def _order() -> CanonicalOrderPayload:
    return CanonicalOrderPayload(
        market_id=0, client_order_index=1, base_amount_ticks=5000, price_ticks=200500,
        is_ask=False, order_type=0, time_in_force=0, reduce_only=False,
        order_expiry_ms=1922000000000, account_index=11, api_key_index=7, nonce=1,
        integrator_account_index=0, integrator_taker_fee=0, integrator_maker_fee=0,
        correlation_id="c",
    )


def _signer(client: FakeSignerClient) -> VenueSigner:
    return VenueSigner(client_factory=lambda **kw: client, base_url="https://api.rh-testnet.lighter.xyz", chain_id=46630)


def test_create_limit_ioc_signs_and_submits_and_returns_sanitized_receipt():
    client = FakeSignerClient()
    receipt = asyncio.run(
        _signer(client).submit_create_limit_ioc(unwrapped_key="0f" * 32, payload=_order())
    )
    assert isinstance(receipt, VenueSubmitReceipt)
    assert client.calls == ["create_order"]
    assert receipt.venue_tx_hash == "0xabc"
    assert receipt.client_order_index == 1
    # No signed tx / key leaks into the receipt.
    for forbidden in ("tx_info", "signed_tx", "private_key", "key"):
        assert not hasattr(receipt, forbidden)


def test_cancel_calls_only_cancel_order():
    client = FakeSignerClient()
    asyncio.run(_signer(client).submit_cancel(
        payload=CanonicalCancelPayload(market_id=0, order_index=5, client_order_index=1,
                                       account_index=11, api_key_index=7, nonce=2, correlation_id="c")))
    assert client.calls == ["cancel_order"]


def test_cancel_all_calls_only_cancel_all():
    client = FakeSignerClient()
    asyncio.run(_signer(client).submit_cancel_all(account_index=11, api_key_index=7,
                                                  market_id=None, nonce=3))
    assert client.calls == ["cancel_all_orders"]


def test_business_rejection_is_reported_not_raised():
    class Rejecting(FakeSignerClient):
        async def create_order(self, **kw):
            self.calls.append("create_order")
            return {"code": 21120, "message": "invalid signature"}

    client = Rejecting()
    receipt = asyncio.run(_signer(client).submit_create_limit_ioc(unwrapped_key="0f" * 32, payload=_order()))
    assert receipt.accepted is False
    assert receipt.reject_code == 21120
    assert receipt.venue_tx_hash is None


def test_forbidden_sdk_methods_never_referenced_in_source():
    src = (pathlib.Path(__file__).resolve().parents[1] / "app" / "venue_signer.py").read_text(encoding="utf-8")
    forbidden = [
        "sign_withdraw", "sign_transfer", "sign_change_api_key", "change_api_key",
        "sign_create_sub_account", "create_sub_account", "sign_update_leverage",
        "sign_update_margin", "sign_mint_shares", "sign_burn_shares",
        "sign_stake", "sign_unstake", "sign_approve_integrator", "sign_modify_order",
        "sign_create_public_pool", "sign_transfer_same_master_account",
    ]
    hits = [tok for tok in forbidden if re.search(re.escape(tok), src)]
    assert hits == [], f"venue_signer references forbidden SDK methods: {hits}"
