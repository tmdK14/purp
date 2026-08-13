"""Offline tests for the signer READ auth-token provider + authenticated venue reads.

The emergency controller holds no API private key, so account-private Lighter reads
(``accountActiveOrders``) need a short-lived token minted by the isolated signer's
``/v1/auth-token``. These tests drive everything with :class:`httpx.MockTransport`
(no network) and prove:

* the token is cached until near expiry, re-minted after expiry, and re-minted after
  the venue rejects it (401 / ``20001``);
* :meth:`VenueReadAdapter.open_order_ids` sends the token on the required header and
  parses orders;
* a token-fetch failure surfaces as :class:`ControllerPortUnavailable` from
  ``open_order_ids`` and as ``True`` from ``unknown_order_outstanding`` — never a
  silent "no open orders";
* the token is never leaked in a repr.
"""
from __future__ import annotations

import httpx
import pytest

from app.adapters import (
    SignerAuthTokenProvider,
    VenueReadAdapter,
)
from app.ports import ControllerPortUnavailable

_SIGNER_BASE = "http://signer.internal"
_VENUE_BASE = "http://venue.internal"
_TOKEN = "super-secret-internal-token-value"


# --------------------------------------------------------------------------- #
# Provider helpers
# --------------------------------------------------------------------------- #
class _Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _minting_handler(state: dict) -> "callable":
    """A signer /v1/auth-token handler that mints a fresh unique token each call and
    counts invocations. ``expires_at_ms`` is anchored to the provided clock."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/auth-token"
        assert request.headers.get("x-internal-token") == _TOKEN
        state["mints"] += 1
        token = f"auth-token-{state['mints']}"
        state["last_token"] = token
        clock = state["clock"]
        expires_at_ms = int((clock.t + state["deadline"]) * 1000)
        return httpx.Response(
            200,
            json={
                "auth_token": token,
                "expires_at_ms": expires_at_ms,
                "account_index": 11,
                "api_key_index": 0,
            },
        )

    return handler


def _provider(handler, *, clock=None, deadline=600, margin=60.0) -> SignerAuthTokenProvider:
    return SignerAuthTokenProvider(
        base_url=_SIGNER_BASE,
        internal_token=_TOKEN,
        account_index=11,
        api_key_index=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        deadline_seconds=deadline,
        refresh_margin_seconds=margin,
        now=clock,
    )


# --------------------------------------------------------------------------- #
# Caching behaviour
# --------------------------------------------------------------------------- #
def test_token_cached_until_near_expiry():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    p = _provider(_minting_handler(state), clock=clock, deadline=600, margin=60.0)

    first = p.token()
    assert first == "auth-token-1"
    # A second call well within the lifetime reuses the cached token (no re-mint).
    clock.t = 1300.0
    assert p.token() == "auth-token-1"
    assert state["mints"] == 1


def test_expiry_triggers_refresh():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    p = _provider(_minting_handler(state), clock=clock, deadline=600, margin=60.0)

    assert p.token() == "auth-token-1"
    # Advance to within the refresh margin of expiry (expiry=1600, margin=60 -> >=1540).
    clock.t = 1545.0
    assert p.token() == "auth-token-2"
    assert state["mints"] == 2


def test_invalidate_forces_refresh():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    p = _provider(_minting_handler(state), clock=clock, deadline=600, margin=60.0)

    assert p.token() == "auth-token-1"
    p.invalidate()
    assert p.token() == "auth-token-2"
    assert state["mints"] == 2


def test_provider_never_leaks_token_in_repr():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    p = _provider(_minting_handler(state), clock=clock)
    p.token()
    assert "auth-token-1" not in repr(p)
    assert _TOKEN not in repr(p)


# --------------------------------------------------------------------------- #
# Fetch failures fail closed
# --------------------------------------------------------------------------- #
def test_fetch_transport_error_raises_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    p = _provider(handler)
    with pytest.raises(ControllerPortUnavailable):
        p.token()


def test_fetch_non_2xx_raises_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "signer down"})

    p = _provider(handler)
    with pytest.raises(ControllerPortUnavailable):
        p.token()


def test_fetch_missing_token_raises_unavailable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"expires_at_ms": 123})

    p = _provider(handler)
    with pytest.raises(ControllerPortUnavailable):
        p.token()


# --------------------------------------------------------------------------- #
# VenueReadAdapter — authenticated reads
# --------------------------------------------------------------------------- #
def _venue(handler, *, provider=None) -> VenueReadAdapter:
    return VenueReadAdapter(
        base_url=_VENUE_BASE,
        account_index=11,
        market_id=2,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        auth_token_provider=provider,
    )


def _static_provider(token="auth-token-static") -> SignerAuthTokenProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "auth_token": token,
                "expires_at_ms": 10**15,  # far future -> never re-mints
                "account_index": 11,
                "api_key_index": 0,
            },
        )

    return _provider(handler, clock=_Clock(0.0))


def test_open_order_ids_sends_credential_and_parses():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/accountActiveOrders"
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "code": 200,
                "orders": [
                    {"order_index": 100, "status": "open"},
                    {"order_index": 101, "status": "open"},
                ],
            },
        )

    adapter = _venue(handler, provider=_static_provider("auth-token-static"))
    assert list(adapter.open_order_ids("42")) == ["100", "101"]
    assert seen["authorization"] == "auth-token-static"


def test_venue_401_triggers_token_refresh_then_succeeds():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    provider = _provider(_minting_handler(state), clock=clock)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            # First attempt: the venue rejects the token as missing/expired.
            return httpx.Response(401, json={"code": 20001, "message": "auth empty"})
        # Retry with the freshly re-minted token succeeds.
        assert request.headers.get("authorization") == "auth-token-2"
        return httpx.Response(
            200, json={"code": 200, "orders": [{"order_index": 7, "status": "open"}]}
        )

    adapter = _venue(handler, provider=provider)
    assert list(adapter.open_order_ids("42")) == ["7"]
    assert state["mints"] == 2  # initial mint + one refresh after the 401


def test_venue_business_20001_triggers_refresh():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    provider = _provider(_minting_handler(state), clock=clock)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            # HTTP 200 but a 20001 business error (as observed against mainnet).
            return httpx.Response(200, json={"code": 20001, "message": "auth empty"})
        return httpx.Response(
            200, json={"code": 200, "orders": [{"order_index": 9, "status": "open"}]}
        )

    adapter = _venue(handler, provider=provider)
    assert list(adapter.open_order_ids("42")) == ["9"]
    assert state["mints"] == 2


# --------------------------------------------------------------------------- #
# Token-fetch failure must NEVER become a silent "no open orders".
# --------------------------------------------------------------------------- #
def _failing_provider() -> SignerAuthTokenProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("signer unreachable")

    return _provider(handler)


def test_token_fetch_failure_raises_from_open_order_ids():
    def venue_handler(request: httpx.Request) -> httpx.Response:  # never reached
        raise AssertionError("venue must not be called without a token")

    adapter = _venue(venue_handler, provider=_failing_provider())
    with pytest.raises(ControllerPortUnavailable):
        adapter.open_order_ids("42")


def test_token_fetch_failure_makes_unknown_order_outstanding_true():
    def venue_handler(request: httpx.Request) -> httpx.Response:  # never reached
        raise AssertionError("venue must not be called without a token")

    adapter = _venue(venue_handler, provider=_failing_provider())
    # Cannot confirm order state -> assume an unknown order is outstanding (blocks).
    assert adapter.unknown_order_outstanding("42") is True


def test_persistent_venue_401_after_refresh_raises():
    clock = _Clock(1000.0)
    state = {"mints": 0, "deadline": 600, "clock": clock, "last_token": None}
    provider = _provider(_minting_handler(state), clock=clock)

    def handler(request: httpx.Request) -> httpx.Response:
        # The venue rejects every attempt: a second rejection must propagate.
        return httpx.Response(401, json={"code": 20001, "message": "auth empty"})

    adapter = _venue(handler, provider=provider)
    with pytest.raises(ControllerPortUnavailable):
        adapter.open_order_ids("42")
    assert state["mints"] == 2  # initial + one refresh, then gives up


# --------------------------------------------------------------------------- #
# Without a provider the adapter is unchanged (unauthenticated reads still work).
# --------------------------------------------------------------------------- #
def test_no_provider_sends_no_auth_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(
            200, json={"code": 200, "orders": [{"order_index": 5, "status": "open"}]}
        )

    adapter = _venue(handler, provider=None)
    assert list(adapter.open_order_ids("42")) == ["5"]
    assert seen["authorization"] is None
