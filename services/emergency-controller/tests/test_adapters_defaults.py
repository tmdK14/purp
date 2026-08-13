"""The DEFAULT clock paths must work.

Every other adapter test injects ``now`` / ``now_ms``, so the module-level
defaults were never executed and a missing ``import time`` survived a green
suite. In production those defaults are exactly what runs: the emergency
flatten failed with ``NameError: name 'time' is not defined`` while a real
position stayed open. These tests call the defaults directly.
"""
from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from app import adapters


def test_fencing_token_provider_default_clock_works():
    token = adapters._monotonic_fencing_token_provider()()
    assert isinstance(token, int) and token > 0


def test_signer_control_builds_and_submits_with_default_clock():
    """Exercises the default now_ms path end to end against a mock transport."""
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        return httpx.Response(200, json={"status": "submitted", "tx_hash": "0xabc"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    signer = adapters.SignerControlAdapter(
        base_url="http://signer:8080",
        internal_token="t",
        environment="mainnet",
        account_index=1221,
        api_key_index=2,
        market_id=0,
        client=client,
        fencing_token_provider=adapters._monotonic_fencing_token_provider(),
    )

    class Plan:
        reduce_only = True
        is_ask = True
        quantity = Decimal("0.0054")
        limit_price = Decimal("1878.12")
        slippage_bps = Decimal("10")

    ref = signer.submit_reduce_only("6", Plan())
    assert ref
    assert seen["body"], "the request must actually have been built and sent"


def test_venue_reads_default_clock_does_not_raise():
    """book_is_fresh uses the default wall clock when none is injected."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "asks": [], "bids": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    venue = adapters.VenueReadAdapter(
        base_url="https://api.rh.lighter.xyz",
        account_index=1221,
        market_id=0,
        client=client,
    )
    # Must fail CLOSED (no price, not fresh) rather than raising NameError.
    assert venue.reference_price("6") is None
    assert venue.book_is_fresh("6") is False
