"""Mainnet-live increment — REAL Lighter registration submit backend.

Offline: every request is served by an ``httpx.MockTransport`` so these tests never
open a socket. The contract under test is the boundary
:class:`LighterRegistrationSubmitBackend` enforces when POSTing an owner-signed
ChangePubKey to ``/api/v1/sendTx`` and resolving the next nonce via
``/api/v1/nextNonce``:

* form-encoded submit with ``tx_type = CHANGE_PUB_KEY_TX_TYPE`` and the exact,
  upstream-produced ``tx_info`` passed straight through,
* fail-closed + sanitized errors on venue-code / http / transport failures that
  NEVER echo the tx_info or any signature material,
* nonce resolution that returns a parsed int and never defaults to 0.
"""
from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest

from app.signer.lighter_boundary import SignerBoundaryError
from app.signer.lighter_changepubkey import CHANGE_PUB_KEY_TX_TYPE
from app.signer.registration_http_backends import LighterRegistrationSubmitBackend
from app.venues.lighter.endpoint_profile import endpoint_profile

# A realistic serialized owner-signed tx_info (carries an L1Sig). No test may assert
# on this content leaking into an error message/log.
TX_INFO = (
    '{"AccountIndex":42,"ApiKeyIndex":3,"Nonce":7,'
    '"PubKey":"0xPUBLICKEY",'
    '"L1Sig":"0xdeadbeefsignaturematerialthatmustnotleak"}'
)
SECRET_FRAGMENTS = ("L1Sig", "deadbeef", "signaturematerial", TX_INFO)

MAINNET_API = endpoint_profile("mainnet").api_url.rstrip("/")


def _signed_tx() -> dict:
    """The signed_tx structure the owner-signing adapter produces (tx_info in owner_ref)."""
    return {
        "operation": "change_pub_key",
        "owner_ref": TX_INFO,
        "account_index": 42,
        "api_key_index": 3,
        "new_public_key": "0xPUBLICKEY",
        "signing_domain_chain_id": 466324,
    }


def _backend(handler, *, environment="mainnet", timeout=10.0):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return LighterRegistrationSubmitBackend(
        environment=environment, client=client, timeout=timeout
    )


# --------------------------------------------------------------------------- #
# submit — happy path + wire contract
# --------------------------------------------------------------------------- #
def test_submit_posts_form_encoded_change_pub_key():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["content_type"] = request.headers.get("content-type")
        seen["body"] = request.content.decode("utf-8")
        return httpx.Response(200, json={"code": 200, "tx_hash": "0xTXHASH"})

    tx_hash = _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())

    assert tx_hash == "0xTXHASH"
    assert seen["method"] == "POST"
    assert seen["url"] == MAINNET_API + "/api/v1/sendTx"
    assert seen["content_type"].startswith("application/x-www-form-urlencoded")

    parsed = parse_qs(seen["body"])
    # tx_type is the ChangePubKey type (8), sourced from the module constant.
    assert parsed["tx_type"] == [str(CHANGE_PUB_KEY_TX_TYPE)]
    assert CHANGE_PUB_KEY_TX_TYPE == 8
    # The exact upstream tx_info is passed straight through (no mutation).
    assert parsed["tx_info"] == [TX_INFO]
    # price_protection must NOT be sent.
    assert "price_protection" not in parsed


def test_submit_returns_venue_tx_hash():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "tx_hash": "0xABCDEF123", "message": "ok"})

    assert (
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())
        == "0xABCDEF123"
    )


# --------------------------------------------------------------------------- #
# submit — fail-closed + sanitized
# --------------------------------------------------------------------------- #
def _assert_sanitized(message: str) -> None:
    for fragment in SECRET_FRAGMENTS:
        assert fragment not in message


def test_submit_venue_error_code_raises_sanitized():
    def handler(request: httpx.Request) -> httpx.Response:
        # HTTP 200 but a non-200 venue code -> failure.
        return httpx.Response(200, json={"code": 21120, "message": "invalid nonce"})

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())

    message = str(exc.value)
    assert "21120" in message  # the venue code is surfaced
    _assert_sanitized(message)


def test_submit_non_2xx_http_raises_sanitized():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "unavailable"})

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())

    message = str(exc.value)
    assert "503" in message
    _assert_sanitized(message)


def test_submit_transport_error_raises_sanitized():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())

    _assert_sanitized(str(exc.value))


def test_submit_timeout_raises_sanitized():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())

    _assert_sanitized(str(exc.value))


def test_submit_missing_tx_hash_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "message": "ok"})

    with pytest.raises(SignerBoundaryError):
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())


def test_submit_malformed_body_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    with pytest.raises(SignerBoundaryError):
        _backend(handler).submit(operation="change_pub_key", signed_tx=_signed_tx())


def test_submit_missing_tx_info_raises_without_leaking():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - not reached
        return httpx.Response(200, json={"code": 200, "tx_hash": "0xX"})

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).submit(
            operation="change_pub_key",
            signed_tx={"operation": "change_pub_key", "account_index": 1},
        )
    _assert_sanitized(str(exc.value))


# --------------------------------------------------------------------------- #
# availability
# --------------------------------------------------------------------------- #
def test_is_available_true_when_configured():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    backend = LighterRegistrationSubmitBackend(environment="mainnet", client=client)
    assert backend.is_available() is True


def test_is_available_false_without_client():
    backend = LighterRegistrationSubmitBackend(environment="mainnet")
    assert backend.is_available() is False
    with pytest.raises(SignerBoundaryError):
        backend.submit(operation="change_pub_key", signed_tx=_signed_tx())


def test_is_available_false_for_unknown_environment():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    backend = LighterRegistrationSubmitBackend(environment="wonderland", client=client)
    assert backend.is_available() is False


def test_client_and_factory_are_mutually_exclusive():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    with pytest.raises(SignerBoundaryError):
        LighterRegistrationSubmitBackend(
            environment="mainnet", client=client, client_factory=lambda: client
        )


def test_client_factory_is_used_and_closed():
    created: list[httpx.Client] = []

    def factory() -> httpx.Client:
        client = httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"code": 200, "tx_hash": "0xF"})
            )
        )
        created.append(client)
        return client

    backend = LighterRegistrationSubmitBackend(environment="mainnet", client_factory=factory)
    assert backend.submit(operation="change_pub_key", signed_tx=_signed_tx()) == "0xF"
    assert len(created) == 1
    assert created[0].is_closed  # factory-owned clients are closed after use


# --------------------------------------------------------------------------- #
# resolve_next_nonce
# --------------------------------------------------------------------------- #
def test_resolve_next_nonce_returns_parsed_int():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        return httpx.Response(200, json={"code": 200, "nonce": 11})

    nonce = _backend(handler).resolve_next_nonce(account_index=42, api_key_index=3)

    assert nonce == 11
    assert seen["method"] == "GET"
    assert seen["url"].startswith(MAINNET_API + "/api/v1/nextNonce")
    assert "account_index=42" in seen["url"]
    assert "api_key_index=3" in seen["url"]


def test_resolve_next_nonce_zero_is_returned_not_defaulted():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200, "nonce": 0})

    assert _backend(handler).resolve_next_nonce(account_index=1, api_key_index=0) == 0


def test_resolve_next_nonce_malformed_body_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 200})  # no nonce field

    with pytest.raises(SignerBoundaryError):
        _backend(handler).resolve_next_nonce(account_index=1, api_key_index=0)


def test_resolve_next_nonce_venue_error_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 21100, "message": "bad account"})

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).resolve_next_nonce(account_index=1, api_key_index=0)
    assert "21100" in str(exc.value)


def test_resolve_next_nonce_non_2xx_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "boom"})

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).resolve_next_nonce(account_index=1, api_key_index=0)
    assert "500" in str(exc.value)


def test_resolve_next_nonce_transport_error_raises_sanitized():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(SignerBoundaryError) as exc:
        _backend(handler).resolve_next_nonce(account_index=1, api_key_index=0)
    _assert_sanitized(str(exc.value))
