"""Plan 6A — HTTP backends bridging registration to the isolated signer.

Offline: the transport (``http_post``) is injected as a fake so these tests never
touch the network or a real signer. The contract under test is the boundary the
API-side ``SignerKeygenHttpBackend`` enforces when calling the signer's PRIVATE
``/v1/generate-api-key`` endpoint: it returns ONLY ``(public_key, fingerprint)``
and REFUSES any response that looks like it carries private-key material.
"""
from __future__ import annotations

import pytest

from app.signer.lighter_boundary import SignerBoundaryError
from app.signer.registration_http_backends import (
    DisabledRegistrationSubmitBackend,
    SignerChangePubKeyHttpBackend,
    SignerKeygenHttpBackend,
)

BASE_URL = "http://signer.internal:8080"
TOKEN = "internal-secret-token"


def _recording_post(status, payload):
    """A fake ``http_post`` that records its call args and returns a canned result."""
    calls: list[dict] = []

    def _post(url, body, headers, timeout):
        calls.append({"url": url, "body": body, "headers": headers, "timeout": timeout})
        return status, payload

    return _post, calls


def _backend(post, *, account_index=5, api_key_index=2):
    return SignerKeygenHttpBackend(
        base_url=BASE_URL,
        internal_token=TOKEN,
        account_index=account_index,
        api_key_index=api_key_index,
        http_post=post,
    )


# --------------------------------------------------------------------------- #
# Happy path + wire contract
# --------------------------------------------------------------------------- #
def test_generate_keypair_returns_public_and_fingerprint():
    post, calls = _recording_post(
        200,
        {
            "account_index": 5,
            "api_key_index": 2,
            "public_key": "0xPUBLIC",
            "fingerprint": "abc123def4567890",
            "created": True,
            "service": "purp-lighter-signer",
        },
    )
    public_key, fingerprint = _backend(post).generate_keypair()

    assert public_key == "0xPUBLIC"
    assert fingerprint == "abc123def4567890"

    assert len(calls) == 1
    call = calls[0]
    # Path is the signer's private keygen endpoint.
    assert call["url"] == BASE_URL + "/v1/generate-api-key"
    # Internal-token auth header is sent.
    assert call["headers"]["X-Internal-Token"] == TOKEN
    # The slot coordinates are sent in the body.
    assert call["body"] == {"account_index": 5, "api_key_index": 2}


def test_generate_keypair_accepts_public_key_fingerprint_alias():
    post, _ = _recording_post(
        200, {"public_key": "0xPUB", "public_key_fingerprint": "ffee00112233"}
    )
    public_key, fingerprint = _backend(post).generate_keypair()
    assert public_key == "0xPUB"
    assert fingerprint == "ffee00112233"


# --------------------------------------------------------------------------- #
# Fail-closed responses
# --------------------------------------------------------------------------- #
def test_non_200_status_raises():
    post, _ = _recording_post(503, {"detail": "unavailable"})
    with pytest.raises(SignerBoundaryError):
        _backend(post).generate_keypair()


def test_missing_public_key_raises():
    post, _ = _recording_post(200, {"fingerprint": "abc123def4567890"})
    with pytest.raises(SignerBoundaryError):
        _backend(post).generate_keypair()


def test_missing_fingerprint_raises():
    post, _ = _recording_post(200, {"public_key": "0xPUBLIC"})
    with pytest.raises(SignerBoundaryError):
        _backend(post).generate_keypair()


def test_private_key_material_in_response_refused():
    post, _ = _recording_post(
        200,
        {
            "public_key": "0xPUBLIC",
            "fingerprint": "abc123def4567890",
            "private_key": "0xLEAKED-PRIVATE",
        },
    )
    with pytest.raises(SignerBoundaryError):
        _backend(post).generate_keypair()


# --------------------------------------------------------------------------- #
# Construction guards
# --------------------------------------------------------------------------- #
def test_empty_base_url_refused_at_construction():
    with pytest.raises(SignerBoundaryError):
        SignerKeygenHttpBackend(
            base_url="", internal_token=TOKEN, account_index=1, api_key_index=0
        )


def test_empty_token_refused_at_construction():
    with pytest.raises(SignerBoundaryError):
        SignerKeygenHttpBackend(
            base_url=BASE_URL, internal_token="", account_index=1, api_key_index=0
        )


# --------------------------------------------------------------------------- #
# ChangePubKey payload backend — the registration payload MUST come from the signer
# (built against its OWN custodied key), never from a locally generated throwaway key.
# --------------------------------------------------------------------------- #
def _cpk_backend(post, *, account_index=1221, api_key_index=2, nonce=7, skip_nonce=0):
    return SignerChangePubKeyHttpBackend(
        base_url=BASE_URL,
        internal_token=TOKEN,
        account_index=account_index,
        api_key_index=api_key_index,
        nonce=nonce,
        skip_nonce=skip_nonce,
        http_post=post,
    )


def test_change_pub_key_payload_returns_tuple_and_sends_no_public_key():
    post, calls = _recording_post(
        200,
        {
            "tx_type": 8,
            "tx_info": '{"AccountIndex": 1221, "ApiKeyIndex": 2, "L1Sig": ""}',
            "message_to_sign": "Register Lighter Account",
            "account_index": 1221,
            "api_key_index": 2,
        },
    )
    tx_type, tx_info, message = _cpk_backend(post).fetch_payload()
    assert tx_type == 8
    assert '"AccountIndex": 1221' in tx_info
    assert message == "Register Lighter Account"

    assert len(calls) == 1
    call = calls[0]
    # It targets the signer's private change-pub-key-payload endpoint with auth.
    assert call["url"] == BASE_URL + "/v1/change-pub-key-payload"
    assert call["headers"]["X-Internal-Token"] == TOKEN
    # CRITICAL: the request carries the slot + nonce, but NO public key — the signer
    # registers only its OWN custodied key, so a caller cannot inject another key.
    assert call["body"] == {
        "account_index": 1221,
        "api_key_index": 2,
        "nonce": 7,
        "skip_nonce": 0,
    }
    assert not any("public" in k.lower() or "key" == k.lower() for k in call["body"])


def test_change_pub_key_payload_non_200_raises():
    post, _ = _recording_post(503, {"detail": "no custody key for slot"})
    with pytest.raises(SignerBoundaryError):
        _cpk_backend(post).fetch_payload()


@pytest.mark.parametrize(
    "payload",
    [
        {"tx_info": "{}", "message_to_sign": "m"},  # missing tx_type
        {"tx_type": 8, "message_to_sign": "m"},  # missing tx_info
        {"tx_type": 8, "tx_info": "{}"},  # missing message_to_sign
        {"tx_type": True, "tx_info": "{}", "message_to_sign": "m"},  # bool tx_type
        {"tx_type": 8, "tx_info": "", "message_to_sign": "m"},  # empty tx_info
    ],
)
def test_change_pub_key_payload_malformed_raises(payload):
    post, _ = _recording_post(200, payload)
    with pytest.raises(SignerBoundaryError):
        _cpk_backend(post).fetch_payload()


def test_change_pub_key_payload_private_material_refused():
    post, _ = _recording_post(
        200,
        {
            "tx_type": 8,
            "tx_info": "{}",
            "message_to_sign": "m",
            "private_key": "0xLEAKED",
        },
    )
    with pytest.raises(SignerBoundaryError):
        _cpk_backend(post).fetch_payload()


def test_change_pub_key_backend_construction_guards():
    with pytest.raises(SignerBoundaryError):
        SignerChangePubKeyHttpBackend(
            base_url="", internal_token=TOKEN, account_index=1, api_key_index=0, nonce=0
        )
    with pytest.raises(SignerBoundaryError):
        SignerChangePubKeyHttpBackend(
            base_url=BASE_URL, internal_token="", account_index=1, api_key_index=0, nonce=0
        )


def test_change_pub_key_transport_error_sanitized():
    def _raise(url, body, headers, timeout):
        raise SignerBoundaryError("signer keygen transport error: URLError")

    with pytest.raises(SignerBoundaryError) as exc:
        _cpk_backend(_raise).fetch_payload()
    # No token or payload material leaks into the sanitized message.
    assert TOKEN not in str(exc.value)


# --------------------------------------------------------------------------- #
# Disabled submit backend
# --------------------------------------------------------------------------- #
def test_disabled_submit_backend_unavailable_and_fails_closed():
    backend = DisabledRegistrationSubmitBackend()
    assert backend.is_available() is False
    with pytest.raises(SignerBoundaryError):
        backend.submit(operation="change_pub_key", signed_tx={"any": "thing"})
