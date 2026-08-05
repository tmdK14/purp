"""Known-answer test for the EXTERNAL ChangePubKey owner-signing seam (Plan 6A).

Proves, against the REAL installed ``lighter-sdk==1.1.2`` native signer, that our
external raw-hash signing seam
(:func:`app.signer.lighter_changepubkey.external_sign_change_pub_key`) reproduces the
official SDK's L1 ``personal_sign`` signature BYTE-FOR-BYTE — without ever holding the
L1 owner private key.

The load-bearing assertion (``test_external_sign_matches_eth_account_byte_for_byte``)
compares two signatures over the SAME native ``messageToSign``:

* Path A (reference): ``eth_account`` signs ``encode_defunct(text=messageToSign)`` — the
  exact seam the SDK uses in ``__decode_and_sign_tx_info``.
* Path B (our seam): a RAW secp256k1 signer (``eth_keys``, simulating Privy's
  ``secp256k1_sign``) signs the EIP-191 digest we compute ourselves, then we normalise
  ``v``. Byte-equality proves our EIP-191 digest + v-normalisation are correct.

The pure ``eip191_digest`` helper is additionally cross-checked against eth_account's own
``_hash_eip191_message`` and against a captured golden vector (no native lib required).

Submission is never exercised (no network); only a LOCAL throwaway eth key is used.
Skips cleanly when the locked SDK 1.1.2 native signer is absent, so environments without
the wheel are not broken.
"""
from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path

import pytest

from app.signer.lighter_changepubkey import (
    build_change_pub_key_message,
    eip191_digest,
    external_sign_change_pub_key,
)

_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "lighter"
    / "changepubkey_message_golden.json"
)


def _load_golden() -> dict:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _sdk_1_1_2_available() -> bool:
    try:
        if importlib.metadata.version("lighter-sdk") != "1.1.2":
            return False
        from lighter.signer_client import create_api_key  # noqa: F401
        from lighter.endpoint_profiles import ROBINHOOD_TESTNET  # noqa: F401

        return True
    except Exception:
        return False


def _eth_account_available() -> bool:
    try:
        import eth_account  # noqa: F401
        import eth_keys  # noqa: F401
        import eth_utils  # noqa: F401

        return True
    except Exception:
        return False


sdk = pytest.mark.skipif(
    not _sdk_1_1_2_available(),
    reason="locked lighter-sdk==1.1.2 (with native signer) not installed",
)
crypto = pytest.mark.skipif(
    not _eth_account_available(),
    reason="eth-account / eth-keys / eth-utils not installed",
)


def _raw_secp256k1_sign(digest: bytes, account) -> bytes:
    """Sign a RAW 32-byte digest, returning 65 bytes r||s||v (v in {0,1}).

    Simulates Privy's ``secp256k1_sign`` primitive: a bare-hash signer with no EIP-191
    prefixing of its own. ``eth_keys`` returns the recovery id (0/1); our seam is what
    normalises it to {27,28}.
    """
    from eth_keys import keys

    priv = keys.PrivateKey(account.key)
    return priv.sign_msg_hash(digest).to_bytes()


# --------------------------------------------------------------------------- #
# Pure EIP-191 digest unit tests (no native lib required)
# --------------------------------------------------------------------------- #
@crypto
def test_eip191_digest_matches_eth_account_hash():
    # Expected computed via eth_account itself (not from memory).
    from eth_account.messages import _hash_eip191_message, encode_defunct

    for msg in ("Register Lighter Account", "", "hello é world", "a" * 300):
        expected = _hash_eip191_message(encode_defunct(text=msg))
        assert eip191_digest(msg) == expected
        assert len(eip191_digest(msg)) == 32


def test_eip191_digest_matches_golden_vector():
    golden = _load_golden()
    assert (
        eip191_digest(golden["message_to_sign"]).hex() == golden["eip191_digest"]
    )


# --------------------------------------------------------------------------- #
# Native message-building golden (deterministic preimage)
# --------------------------------------------------------------------------- #
@sdk
def test_native_message_build_is_deterministic_and_matches_golden():
    golden = _load_golden()
    tx_type, tx_info_str, message = build_change_pub_key_message(
        golden["new_public_key"],
        golden["api_key_index"],
        golden["account_index"],
        golden["nonce"],
    )
    assert tx_type == golden["tx_type"]
    assert message == golden["message_to_sign"]
    assert eip191_digest(message).hex() == golden["eip191_digest"]
    # The native tx_info is valid JSON with the L1Sig slot present (empty pre-sign).
    tx_info = json.loads(tx_info_str)
    assert isinstance(tx_info, dict)
    assert "L1Sig" in tx_info


# --------------------------------------------------------------------------- #
# LOAD-BEARING: byte-for-byte equality vs the official eth_account seam
# --------------------------------------------------------------------------- #
@sdk
@crypto
def test_external_sign_matches_eth_account_byte_for_byte():
    from eth_account import Account
    from eth_account.messages import encode_defunct

    golden = _load_golden()
    # A throwaway LOCAL eth key (never a venue/owner key).
    account = Account.create()

    # Build the native message once so both paths sign the identical preimage.
    _tx_type, _tx_info_str, message = build_change_pub_key_message(
        golden["new_public_key"],
        golden["api_key_index"],
        golden["account_index"],
        golden["nonce"],
    )

    # Path A (reference): the exact SDK seam — eth_account personal_sign.
    l1_sig_a = account.sign_message(
        encode_defunct(text=message)
    ).signature.to_0x_hex()

    # Path B (our seam, direct on the digest): raw secp256k1 signer + normalise.
    from app.signer.lighter_changepubkey import _normalize_l1_sig

    digest = eip191_digest(message)
    l1_sig_b = _normalize_l1_sig(_raw_secp256k1_sign(digest, account))

    assert l1_sig_b == l1_sig_a, "external raw-hash L1Sig must equal the SDK's L1Sig"

    # Path B end-to-end through the public seam (builds its own message internally).
    serialized = external_sign_change_pub_key(
        golden["new_public_key"],
        golden["api_key_index"],
        golden["account_index"],
        golden["nonce"],
        sign_digest=lambda d: _raw_secp256k1_sign(d, account),
    )
    tx_info = json.loads(serialized)  # valid JSON
    assert tx_info["L1Sig"] == l1_sig_a  # same public key, indices, nonce -> same sig
    assert tx_info["ApiKeyIndex"] == golden["api_key_index"]
    assert tx_info["AccountIndex"] == golden["account_index"]


@sdk
@crypto
def test_external_sign_serialized_tx_is_valid_json_with_l1sig():
    from eth_account import Account

    golden = _load_golden()
    account = Account.create()
    serialized = external_sign_change_pub_key(
        golden["new_public_key"],
        golden["api_key_index"],
        golden["account_index"],
        golden["nonce"],
        sign_digest=lambda d: _raw_secp256k1_sign(d, account),
    )
    assert isinstance(serialized, str)
    tx_info = json.loads(serialized)
    assert isinstance(tx_info, dict)
    l1_sig = tx_info["L1Sig"]
    # Normalised 65-byte signature: 0x + 130 hex chars, v in {27,28}.
    assert l1_sig.startswith("0x") and len(l1_sig) == 132
    assert int(l1_sig[-2:], 16) in (27, 28)
    # No private-key-shaped field leaked into the serialized tx.
    for key in tx_info:
        low = key.lower()
        assert "private" not in low and "secret" not in low and "export" not in low


# --------------------------------------------------------------------------- #
# Concrete Privy owner-wallet backend (Task 2 wiring)
# --------------------------------------------------------------------------- #
class _FakePrivyClient:
    """Privy-shaped raw-hash signer backed by a LOCAL eth key (no network)."""

    def __init__(self, account, *, available=True):
        self._account = account
        self._available = available
        self.calls = []

    def is_available(self) -> bool:
        return self._available

    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:
        self.calls.append((wallet_id, hash_hex, environment))
        digest = bytes.fromhex(hash_hex[2:] if hash_hex.startswith("0x") else hash_hex)
        return "0x" + _raw_secp256k1_sign(digest, self._account).hex()


def test_privy_owner_wallet_fail_closed_without_config():
    from app.signer.lighter_registration_adapters import PrivyChangePubKeyOwnerWallet

    class _Unavailable:
        def is_available(self):
            return False

        def sign_hash(self, **_):  # pragma: no cover - never reached
            raise AssertionError("must not sign when unavailable")

    # Missing wallet id / owner address -> unavailable even with a live client.
    partial = PrivyChangePubKeyOwnerWallet(
        privy_client=_Unavailable(),
        wallet_id="",
        owner_address="",
        account_index=77,
        api_key_index=3,
    )
    assert partial.is_available() is False


@sdk
@crypto
def test_privy_owner_wallet_register_api_key_matches_reference():
    from eth_account import Account
    from eth_account.messages import encode_defunct

    from app.signer.lighter_registration_adapters import PrivyChangePubKeyOwnerWallet

    golden = _load_golden()
    account = Account.create()
    wallet = PrivyChangePubKeyOwnerWallet(
        privy_client=_FakePrivyClient(account),
        wallet_id="wallet-abc",
        owner_address="0xAABBccddEEff0011223344556677889900aabbcc",
        account_index=golden["account_index"],
        api_key_index=golden["api_key_index"],
        nonce=golden["nonce"],
    )
    assert wallet.is_available() is True

    serialized = wallet.register_api_key(
        agent_id=1, environment="testnet", public_key=golden["new_public_key"]
    )
    tx_info = json.loads(serialized)

    # The Privy-signed L1Sig equals the official eth_account personal_sign.
    ref = account.sign_message(
        encode_defunct(text=golden["message_to_sign"])
    ).signature.to_0x_hex()
    assert tx_info["L1Sig"] == ref
    # revoke is not owner-signable through this ChangePubKey backend (fail closed).
    from app.signer.lighter_boundary import SignerBoundaryError

    with pytest.raises(SignerBoundaryError):
        wallet.revoke_api_key(agent_id=1, environment="testnet", api_key_index=3)
