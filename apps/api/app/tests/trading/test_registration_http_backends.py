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
# Disabled submit backend
# --------------------------------------------------------------------------- #
def test_disabled_submit_backend_unavailable_and_fails_closed():
    backend = DisabledRegistrationSubmitBackend()
    assert backend.is_available() is False
    with pytest.raises(SignerBoundaryError):
        backend.submit(operation="change_pub_key", signed_tx={"any": "thing"})
