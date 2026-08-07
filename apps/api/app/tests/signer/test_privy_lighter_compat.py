"""Plan 6 — Privy↔Lighter known-answer compatibility proof (scaffold).

SKIPPED until PRIVY_* credentials + the official Lighter testnet SDK/facts exist.
When enabled it must: build a canonical payload, produce the reference Lighter
signature, sign the identical hash via Privy, and assert recovered-signer +
encoding match, then submit to Lighter testnet and verify the ack.
"""
import os
import pytest

pytestmark = pytest.mark.skipif(
    not (os.environ.get("PRIVY_APP_ID") and os.environ.get("LIGHTER_TESTNET_API_KEY")),
    reason="needs live PRIVY_* + Lighter testnet credentials/facts (blocked)",
)


def test_privy_signature_is_lighter_compatible():  # pragma: no cover - blocked
    pytest.fail("implement once PRIVY_* + official Lighter facts/SDK are provided")
