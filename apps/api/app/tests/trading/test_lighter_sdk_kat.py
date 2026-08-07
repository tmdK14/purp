"""Known-answer verification of the locked official Lighter SDK (Plan 6A §2).

Proves, against the REAL installed ``lighter-sdk``:
  * distribution version is exactly ``1.1.2``;
  * the official ``ROBINHOOD_TESTNET`` endpoint profile is present with the
    verified api_url and signing-domain ``chain_id == 300``;
  * the native signer library loads (a local keypair can be generated);
  * a ``SignerClient`` pinned to chain_id 300 signs a fixed create-order whose
    **canonical transaction payload is deterministic** — every field except the
    randomized Schnorr ``Sig`` is byte-identical across repeated signs.

Uses only a LOCALLY generated throwaway key (never a venue/private key). Skips
cleanly (never fails) when the locked SDK 1.1.2 or its native signer is absent,
so environments without the signer wheel are not broken; CI/deploy install 1.1.2
and exercise the full known answer.
"""
from __future__ import annotations

import asyncio
import importlib.metadata
import json

import pytest

from app.venues.lighter.endpoint_profile import ROBINHOOD_TESTNET


def _sdk_1_1_2_available() -> bool:
    try:
        if importlib.metadata.version("lighter-sdk") != "1.1.2":
            return False
        from lighter.endpoint_profiles import ROBINHOOD_TESTNET  # noqa: F401
        from lighter.signer_client import create_api_key  # noqa: F401
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _sdk_1_1_2_available(),
    reason="locked lighter-sdk==1.1.2 (with native signer) not installed",
)


def test_distribution_version_is_exactly_1_1_2():
    assert importlib.metadata.version("lighter-sdk") == "1.1.2"


def test_official_profile_matches_locked_values():
    from lighter.endpoint_profiles import ROBINHOOD_TESTNET as SDK

    assert SDK.name == "robinhood_testnet"
    assert SDK.api_url == ROBINHOOD_TESTNET.api_url == "https://api.rh-testnet.lighter.xyz"
    assert SDK.ws_url == ROBINHOOD_TESTNET.ws_url
    assert SDK.chain_id == ROBINHOOD_TESTNET.chain_id == 300


def test_native_signer_loads_and_generates_local_key():
    from lighter.signer_client import create_api_key

    priv, pub, err = create_api_key()  # local throwaway key; NOT a venue key
    assert not err, err
    assert priv and pub and priv != pub


# Fully-fixed create-order inputs (fixed order_expiry so nothing is time-based).
_FIXED_EXPIRY = 1900000000000
_FIXED = dict(
    market_index=0, client_order_index=1, base_amount=50, price=150000,
    is_ask=False, order_type=0, time_in_force=1, order_expiry=_FIXED_EXPIRY,
    nonce=7, api_key_index=0,
)


def _sign_twice_payloads():
    from lighter.signer_client import SignerClient, create_api_key, decode_and_free

    async def run():
        priv, _pub, err = create_api_key()
        assert not err, err
        client = SignerClient(
            url=ROBINHOOD_TESTNET.api_url, account_index=1,
            api_private_keys={0: priv}, chain_id=ROBINHOOD_TESTNET.chain_id,
        )
        assert client.chain_id == 300

        def one():
            r = client.signer.SignCreateOrder(
                _FIXED["market_index"], _FIXED["client_order_index"],
                _FIXED["base_amount"], _FIXED["price"], int(_FIXED["is_ask"]),
                _FIXED["order_type"], _FIXED["time_in_force"], False, 0,
                _FIXED["order_expiry"], 0, 0, 0, 0, 0, 0, _FIXED["nonce"],
                _FIXED["api_key_index"], client.account_index,
            )
            tx_info = decode_and_free(r.txInfo)
            err_ = decode_and_free(r.err)
            assert not err_, err_
            return json.loads(tx_info)

        return one(), one()

    return asyncio.run(run())


def test_fixed_order_canonical_payload_is_deterministic():
    a, b = _sign_twice_payloads()
    # Only the randomized Schnorr signature (``Sig``) and the time-based tx auth
    # expiry (``ExpiredAt``, set to now+window inside the signer, independent of
    # the pinned OrderExpiry) may differ between two signs of the same order.
    nondeterministic = {"Sig", "ExpiredAt"}
    differing = {k for k in a if a.get(k) != b.get(k)}
    assert differing <= nondeterministic, f"unexpected non-deterministic fields: {sorted(differing)}"
    # The canonical ORDER payload (everything except those two) is byte-identical.
    stable_a = {k: v for k, v in a.items() if k not in nondeterministic}
    stable_b = {k: v for k, v in b.items() if k not in nondeterministic}
    assert stable_a == stable_b
    # The order-defining fields are all present in the deterministic set.
    for field in ("MarketIndex", "Price", "BaseAmount", "Nonce", "OrderExpiry",
                  "AccountIndex", "ApiKeyIndex", "ClientOrderIndex", "IsAsk", "Type"):
        assert field in stable_a
    # ...and encodes exactly the fixed inputs.
    assert a["MarketIndex"] == 0 and a["Price"] == 150000 and a["BaseAmount"] == 50
    assert a["Nonce"] == 7 and a["OrderExpiry"] == _FIXED_EXPIRY
    assert a["AccountIndex"] == 1 and a["ApiKeyIndex"] == 0
    # A real signature was produced (non-empty) for both signs.
    assert a["Sig"] and b["Sig"]
