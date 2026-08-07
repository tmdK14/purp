"""Test-only deterministic signer (Plan 2).

This exists ONLY under app/tests and must never be imported by app/ runtime
code. It performs no real cryptography and holds no private key: it produces a
reproducible opaque blob from the canonical payload hash so tests can exercise
the VenueSubmissionGateway seam without any signing capability. Production
signing arrives in Plan 3 behind the isolated signer.
"""
from __future__ import annotations

from app.signer.canonical import (
    CanonicalCancelPayload,
    CanonicalOrderPayload,
    canonical_hash,
)
from app.signer.port import SignedCancelRequest, SignedOrderRequest

# Lighter tx types (contract §6 constants): create=14, cancel=15.
_TX_TYPE_CREATE_ORDER = 14
_TX_TYPE_CANCEL_ORDER = 15


class DeterministicTestSigner:
    """A SignerPort implementation for tests. No secrets, no cryptography."""

    def sign_order(self, payload: CanonicalOrderPayload) -> SignedOrderRequest:
        digest = canonical_hash(payload)
        return SignedOrderRequest(
            payload_hash=digest,
            tx_type=_TX_TYPE_CREATE_ORDER,
            tx_info=f"test-signed:{digest}",
            client_order_index=payload.client_order_index,
        )

    def sign_cancel(self, payload: CanonicalCancelPayload) -> SignedCancelRequest:
        digest = canonical_hash(payload)
        return SignedCancelRequest(
            payload_hash=digest,
            tx_type=_TX_TYPE_CANCEL_ORDER,
            tx_info=f"test-signed-cancel:{digest}",
            order_index=payload.order_index,
        )
