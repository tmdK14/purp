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
    eip191_digest,
    external_sign_change_pub_key,
    inspect_change_pub_key_message,
)


def _payload_source_from_golden(golden):
    """A payload source mirroring the signer: builds the deterministic native message.

    In production this is the isolated signer's ``/v1/change-pub-key-payload`` endpoint
    (bound to the real custodied key). Here the KAT uses the offline inspection helper,
    whose ``message_to_sign`` is identical and key-independent.
    """

    def _fetch():
        return inspect_change_pub_key_message(
            golden["new_public_key"],
            golden["api_key_index"],
            golden["account_index"],
            golden["nonce"],
        )

    return _fetch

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
    tx_type, tx_info_str, message = inspect_change_pub_key_message(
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
    _tx_type, _tx_info_str, message = inspect_change_pub_key_message(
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

    # Path B end-to-end through the public seam (payload from the injected source).
    serialized = external_sign_change_pub_key(
        _payload_source_from_golden(golden),
        lambda d: _raw_secp256k1_sign(d, account),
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
        _payload_source_from_golden(golden),
        lambda d: _raw_secp256k1_sign(d, account),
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


class _FakePayloadBackend:
    """Stands in for the isolated signer's /v1/change-pub-key-payload endpoint.

    Records that it was called and returns the deterministic native payload — the SAME
    shape the real signer returns after binding the REAL custodied key. The owner-wallet
    adapter must obtain the payload from THIS source, never build it locally.
    """

    def __init__(self, golden):
        self._golden = golden
        self.calls = 0

    def fetch_payload(self):
        self.calls += 1
        return inspect_change_pub_key_message(
            self._golden["new_public_key"],
            self._golden["api_key_index"],
            self._golden["account_index"],
            self._golden["nonce"],
        )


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
        payload_backend=_FakePayloadBackend(golden),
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


# --------------------------------------------------------------------------- #
# REGRESSION: the submission payload MUST originate from the signer (custodied
# key), and NO production path may build it from a locally generated throwaway
# key. This is the bug that produced ``21120 invalid signature`` on mainnet — the
# native SignChangePubKey signed the L2 ``Sig`` with a discarded random key.
# --------------------------------------------------------------------------- #
def test_external_sign_uses_injected_payload_source_not_a_local_build():
    """external_sign_change_pub_key must consume the INJECTED payload source.

    A recording source proves the seam never builds the payload itself; the L1Sig is
    layered onto the payload the signer produced. No native SDK / throwaway key touched.
    """
    from app.signer.lighter_changepubkey import external_sign_change_pub_key

    calls = {"n": 0}
    sentinel_tx_info = '{"AccountIndex": 1221, "ApiKeyIndex": 2, "L1Sig": ""}'
    sentinel_message = "Register Lighter Account (regression sentinel)"

    def _source():
        calls["n"] += 1
        return (8, sentinel_tx_info, sentinel_message)

    # A deterministic 65-byte r||s||v raw signature (v=0 -> normalised to 27).
    raw_sig = (b"\x11" * 32) + (b"\x22" * 32) + bytes([0])
    signed_digests: list[bytes] = []

    def _sign(digest: bytes) -> bytes:
        signed_digests.append(digest)
        return raw_sig

    serialized = external_sign_change_pub_key(_source, _sign)

    # The payload came from the injected source exactly once (no local build).
    assert calls["n"] == 1
    # The digest signed is the EIP-191 digest of the source's message_to_sign.
    assert signed_digests == [eip191_digest(sentinel_message)]
    tx_info = json.loads(serialized)
    # The source's public fields are preserved and only L1Sig is injected.
    assert tx_info["AccountIndex"] == 1221
    assert tx_info["ApiKeyIndex"] == 2
    assert tx_info["L1Sig"].startswith("0x") and tx_info["L1Sig"].endswith("1b")  # v=27


def test_owner_wallet_refuses_when_no_payload_source_configured():
    """The fail-closed DEFAULT refuses rather than building from a throwaway key.

    A production owner-wallet with no injected payload backend must NOT silently
    fabricate the payload locally (the throwaway-key bug); it fails closed instead.
    """
    from app.signer.lighter_boundary import SignerBoundaryError
    from app.signer.lighter_registration_adapters import PrivyChangePubKeyOwnerWallet

    class _AlwaysAvailablePrivy:
        def is_available(self):
            return True

        def sign_hash(self, **_):  # pragma: no cover - must never be reached
            raise AssertionError("must not sign: payload source is unconfigured")

    wallet = PrivyChangePubKeyOwnerWallet(
        privy_client=_AlwaysAvailablePrivy(),
        wallet_id="wallet-abc",
        owner_address="0xAABBccddEEff0011223344556677889900aabbcc",
        account_index=1221,
        api_key_index=2,
        nonce=0,
        # payload_backend deliberately omitted -> fail-closed refusing default.
    )
    assert wallet.is_available() is True
    with pytest.raises(SignerBoundaryError):
        wallet.register_api_key(agent_id=1, environment="testnet", public_key="0xPUB")


def test_owner_wallet_payload_comes_from_the_signer_backend():
    """The owner-wallet must pull the payload from the injected signer backend.

    Proves the tx submitted downstream originates from the (custodied-key) signer: the
    injected backend is invoked, and the serialized tx carries the backend's tx_info
    fields with only the owner L1Sig added.
    """
    golden = _load_golden()

    class _RecordingBackend:
        def __init__(self):
            self.calls = 0

        def fetch_payload(self):
            self.calls += 1
            # A canned signer-shaped payload (empty L1Sig, signer-built tx_info).
            return (
                8,
                json.dumps(
                    {
                        "AccountIndex": golden["account_index"],
                        "ApiKeyIndex": golden["api_key_index"],
                        "L1Sig": "",
                    }
                ),
                golden["message_to_sign"],
            )

    from app.signer.lighter_registration_adapters import PrivyChangePubKeyOwnerWallet

    class _RawPrivy:
        """Deterministic raw-hash signer without any native/eth dependency."""

        def is_available(self):
            return True

        def sign_hash(self, *, wallet_id, hash_hex, environment):
            # Return a fixed 65-byte r||s||v (v=1 -> normalised to 28).
            return "0x" + ((b"\xaa" * 32) + (b"\xbb" * 32) + bytes([1])).hex()

    backend = _RecordingBackend()
    wallet = PrivyChangePubKeyOwnerWallet(
        privy_client=_RawPrivy(),
        wallet_id="wallet-abc",
        owner_address="0xAABBccddEEff0011223344556677889900aabbcc",
        account_index=golden["account_index"],
        api_key_index=golden["api_key_index"],
        nonce=golden["nonce"],
        payload_backend=backend,
    )
    serialized = wallet.register_api_key(
        agent_id=1, environment="testnet", public_key=golden["new_public_key"]
    )
    # The signer backend produced the payload (exactly once); no local build.
    assert backend.calls == 1
    tx_info = json.loads(serialized)
    assert tx_info["AccountIndex"] == golden["account_index"]
    assert tx_info["ApiKeyIndex"] == golden["api_key_index"]
    # Only the owner L1Sig was added on top of the signer-built payload.
    assert tx_info["L1Sig"].startswith("0x") and tx_info["L1Sig"].endswith("1c")  # v=28


def test_external_sign_seam_does_not_reference_throwaway_key_builder():
    """No production seam builds the payload from a throwaway-key FFI helper.

    Guards against regression: ``external_sign_change_pub_key`` must not call the
    inspection-only ``inspect_change_pub_key_message`` (the throwaway-key builder). We
    assert the production seam obtains its payload strictly from the injected source.
    """
    import inspect as _inspect

    from app.signer import lighter_changepubkey as mod

    src = _inspect.getsource(mod.external_sign_change_pub_key)
    assert "inspect_change_pub_key_message" not in src
    assert "create_api_key" not in src
    assert "CreateClient" not in src
    # The production seam takes an injected payload_source (no local FFI build).
    params = list(_inspect.signature(mod.external_sign_change_pub_key).parameters)
    assert params[0] == "payload_source"
