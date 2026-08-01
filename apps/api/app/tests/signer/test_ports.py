"""Signer and read-auth ports fail closed in production (Plan 2).

Plan 2 ships NO production signing or authenticated-read capability. The
default ports raise, and the require_* helpers treat absence as a safe-stop.
A test-only deterministic signer proves the seam works without any real key.
"""
from __future__ import annotations

import pytest

from app.signer.canonical import CanonicalCancelPayload, CanonicalOrderPayload
from app.signer.port import (
    ReadAuthPort,
    ReadAuthUnavailable,
    SignedCancelRequest,
    SignedOrderRequest,
    SignerPort,
    SignerUnavailable,
    UnavailableReadAuthPort,
    UnavailableSignerPort,
    require_read_auth,
    require_signer,
)


def _order() -> CanonicalOrderPayload:
    return CanonicalOrderPayload(
        market_id=0, client_order_index=100001, base_amount_ticks=5000,
        price_ticks=200500, is_ask=False, order_type=0, time_in_force=0,
        reduce_only=False, order_expiry_ms=1922000000000, account_index=900001,
        api_key_index=7, nonce=42, integrator_account_index=0,
        integrator_taker_fee=0, integrator_maker_fee=0, correlation_id="c1",
    )


def test_default_signer_fails_closed() -> None:
    port = UnavailableSignerPort()
    with pytest.raises(SignerUnavailable):
        port.sign_order(_order())
    with pytest.raises(SignerUnavailable):
        port.sign_cancel(
            CanonicalCancelPayload(
                market_id=0, order_index=1, client_order_index=100001,
                account_index=900001, api_key_index=7, nonce=43, correlation_id="c2",
            )
        )


def test_require_signer_none_raises() -> None:
    with pytest.raises(SignerUnavailable):
        require_signer(None)


def test_require_signer_returns_provided_port() -> None:
    port = UnavailableSignerPort()
    assert require_signer(port) is port


def test_default_read_auth_fails_closed() -> None:
    with pytest.raises(ReadAuthUnavailable):
        UnavailableReadAuthPort().read_token(account_index=900001, api_key_index=7)
    with pytest.raises(ReadAuthUnavailable):
        require_read_auth(None)


def test_test_only_signer_produces_signed_request_without_secrets() -> None:
    """A deterministic fixture signer satisfies the protocol for tests only."""
    from app.tests.signer.support import DeterministicTestSigner

    signer: SignerPort = DeterministicTestSigner()
    signed = signer.sign_order(_order())
    assert isinstance(signed, SignedOrderRequest)
    # It references the payload by hash; it does not carry a private key.
    assert len(signed.payload_hash) == 64
    assert signed.tx_info  # opaque non-empty blob
    fields = set(SignedOrderRequest.__dataclass_fields__)
    assert fields.isdisjoint({"private_key", "secret", "token", "mnemonic"})
    cancel = signer.sign_cancel(
        CanonicalCancelPayload(
            market_id=0, order_index=1, client_order_index=100001,
            account_index=900001, api_key_index=7, nonce=43, correlation_id="c2",
        )
    )
    assert isinstance(cancel, SignedCancelRequest)


def test_ports_are_runtime_checkable_protocols() -> None:
    from app.tests.signer.support import DeterministicTestSigner

    assert isinstance(DeterministicTestSigner(), SignerPort)
    assert isinstance(UnavailableSignerPort(), SignerPort)
    assert isinstance(UnavailableReadAuthPort(), ReadAuthPort)
