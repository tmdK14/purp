"""External owner-signing seam for Lighter API-key registration (ChangePubKey).

Plan 6A extension: replicate the official SDK's L1 owner-signature for the
``SignChangePubKey`` (api-key registration) transaction using an EXTERNAL raw-hash
signer (Privy-shaped ``secp256k1_sign`` over a raw digest) WITHOUT ever holding or
exporting the L1 owner private key.

Reference seam (``lighter/signer_client.py`` ``__decode_and_sign_tx_info``)::

    msg_to_sign_str = decode_and_free(result.messageToSign)
    message = encode_defunct(text=msg_to_sign_str)          # EIP-191 personal_sign
    signature = acct.sign_message(message)                  # eth_account, v in {27,28}
    tx_info['L1Sig'] = signature.signature.to_0x_hex()
    serialized = json.dumps(tx_info)

To reproduce that signature with a raw-hash signer (which signs a bare 32-byte
digest, exactly as Privy's ``secp256k1_sign`` does) we compute the SAME EIP-191
digest ourselves::

    msg_bytes = messageToSign.encode("utf-8")
    eip191    = b"\\x19Ethereum Signed Message:\\n" + str(len(msg_bytes)).encode() + msg_bytes
    digest    = keccak256(eip191)

sign the digest, then normalise ``v`` to ``{27, 28}`` (eth_account convention) so the
serialized ``L1Sig`` is byte-identical to the SDK's. A deterministic known-answer test
(``app/tests/trading/test_changepubkey_external_signing.py``) proves this equality
against the real native SDK.

SECURITY — where the payload is built:
The native ``SignChangePubKey`` signs the transaction's L2 ``Sig`` field with WHATEVER
private key the FFI client is bound to. Building the payload here with a locally
generated THROWAWAY api key therefore produces a tx that proves possession of a
discarded random key, and the venue rejects it (``21120 invalid signature``). The
production payload MUST be built inside the isolated signer, bound to the REAL
custodied key it is registering. Accordingly ``external_sign_change_pub_key`` takes an
INJECTED ``payload_source`` (the signer's ``/v1/change-pub-key-payload`` endpoint) and
NEVER builds the payload locally. The throwaway-key FFI builder survives ONLY as
``inspect_change_pub_key_message`` — an OFFLINE message-INSPECTION / known-answer-test
helper whose L2 ``Sig`` is unsubmittable; no production path may call it.
"""
from __future__ import annotations

import ctypes
import json
from typing import Callable, Tuple

from .lighter_boundary import SignerBoundaryError

# Native SignChangePubKey tx type (verified against SDK 1.1.2 FFI: txType == 8).
CHANGE_PUB_KEY_TX_TYPE = 8

# Skip-nonce flag OFF: the caller manages the nonce explicitly (mirrors SDK default).
_SKIP_NONCE_OFF = 0

# EIP-191 personal_sign prefix (``0x19`` + "Ethereum Signed Message:\n").
_EIP191_PREFIX = b"\x19Ethereum Signed Message:\n"


def _import_sdk(environment: str = "testnet"):
    """Lazily import the native SDK signer seam + the ``environment`` profile.

    The endpoint profile pins the signing-domain ``chain_id`` (and api_url) the native
    message is built for: ``ROBINHOOD_TESTNET`` (300) for testnet, ``ROBINHOOD`` (466324)
    for mainnet. Fail closed for an unknown environment or when the SDK is absent.
    """
    if environment not in ("testnet", "mainnet"):
        raise SignerBoundaryError(
            f"ChangePubKey signing refused unknown environment {environment!r} "
            "(expected 'testnet' or 'mainnet')"
        )
    try:
        from lighter.signer_client import (  # noqa: WPS433 - lazy on purpose
            create_api_key,
            decode_and_free,
            get_signer,
        )

        if environment == "mainnet":
            from lighter.endpoint_profiles import ROBINHOOD as profile
        else:
            from lighter.endpoint_profiles import ROBINHOOD_TESTNET as profile
    except Exception as exc:  # noqa: BLE001 - any import failure is fail-closed
        raise SignerBoundaryError(
            f"lighter native SDK unavailable for ChangePubKey signing: {exc}"
        ) from exc
    return get_signer, create_api_key, decode_and_free, profile


def eip191_digest(message: str) -> bytes:
    """Return the 32-byte EIP-191 ``personal_sign`` digest of ``message``.

    This is exactly the digest ``eth_account.messages.encode_defunct(text=message)``
    hashes before signing, so signing this digest with a raw secp256k1 signer yields
    the same signature the SDK produces. Pure/keyless so it is unit-testable in
    isolation against a hardcoded vector.
    """
    if not isinstance(message, str):
        raise SignerBoundaryError("eip191_digest requires the UTF-8 message string")
    from eth_utils import keccak  # lazy: eth-utils ships with the SDK

    msg_bytes = message.encode("utf-8")
    prefixed = _EIP191_PREFIX + str(len(msg_bytes)).encode("ascii") + msg_bytes
    return keccak(prefixed)


def _normalize_l1_sig(raw: bytes) -> str:
    """Normalise a raw 65-byte ``r||s||v`` signature to the SDK's ``0x`` hex form.

    ``v`` from a raw secp256k1 signer may be a recovery id ``{0, 1}`` (eth_keys /
    typical hardware signers) or already ``{27, 28}`` (eth_account). eth_account's
    ``signature.to_0x_hex()`` always emits ``v in {27, 28}``, so we normalise low ``v``
    by adding 27. The result is byte-identical to the SDK's ``L1Sig``.
    """
    if not isinstance(raw, (bytes, bytearray)) or len(raw) != 65:
        raise SignerBoundaryError(
            "external signer must return a 65-byte r||s||v signature over the digest"
        )
    r = bytes(raw[0:32])
    s = bytes(raw[32:64])
    v = raw[64]
    if v < 27:
        v += 27
    if v not in (27, 28):
        raise SignerBoundaryError(f"unexpected signature recovery id v={raw[64]}")
    return "0x" + (r + s + bytes([v])).hex()


def inspect_change_pub_key_message(
    new_public_key: str,
    api_key_index: int,
    account_index: int,
    nonce: int,
    *,
    skip_nonce: int = _SKIP_NONCE_OFF,
    environment: str = "testnet",
) -> Tuple[int, str, str]:
    """OFFLINE message-INSPECTION / known-answer-test helper — NOT a submittable payload.

    Returns ``(tx_type, tx_info_json_str, message_to_sign)`` built via the direct FFI
    with a THROWAWAY local Lighter-native api key generated solely to satisfy the
    ``CreateClient`` bind. The ``message_to_sign`` is fully determined by the PUBLIC key,
    indices, nonce, and the pinned ``environment`` signing domain (testnet 300 / mainnet
    466324) and is INDEPENDENT of that throwaway key — so this helper is safe for
    deterministic message inspection and the EIP-191 / v-normalisation KAT.

    DANGER: the resulting ``tx_info`` carries an L2 ``Sig`` signed by the DISCARDED
    throwaway key, so it must NEVER be submitted (the venue rejects it with 21120
    invalid signature). Production payloads are built inside the isolated signer bound
    to the REAL custodied key; see :func:`external_sign_change_pub_key`. No production
    path may call this function.

    Mirrors the SDK KAT decode pattern (``decode_and_free`` on every pointer so the
    native runtime frees its own allocations, with fail-closed error handling).
    """
    if not isinstance(new_public_key, str) or not new_public_key:
        raise SignerBoundaryError("change_pub_key requires the new PUBLIC key string")

    get_signer, create_api_key, decode_and_free, profile = _import_sdk(environment)
    signer = get_signer()

    # Throwaway local api key ONLY to bind the offline FFI client. Never returned.
    priv, _pub, keygen_err = create_api_key()
    if keygen_err:
        raise SignerBoundaryError(f"native keygen failed: {keygen_err}")
    err_ptr = signer.CreateClient(
        profile.api_url.encode("utf-8"),
        priv.encode("utf-8"),
        profile.chain_id,
        int(api_key_index),
        int(account_index),
    )
    bind_err = decode_and_free(err_ptr)
    if bind_err:
        raise SignerBoundaryError(f"native CreateClient failed: {bind_err}")

    result = signer.SignChangePubKey(
        ctypes.c_char_p(new_public_key.encode("utf-8")),
        ctypes.c_uint8(int(skip_nonce)),
        ctypes.c_longlong(int(nonce)),
        ctypes.c_int(int(api_key_index)),
        ctypes.c_longlong(int(account_index)),
    )
    # Decode + free EVERY pointer (the native runtime owns the memory).
    err_str = decode_and_free(result.err)
    tx_info_str = decode_and_free(result.txInfo)
    _tx_hash = decode_and_free(result.txHash)
    message_to_sign = decode_and_free(result.messageToSign)

    if err_str:
        raise SignerBoundaryError(f"native SignChangePubKey failed: {err_str}")
    if not tx_info_str or not message_to_sign:
        raise SignerBoundaryError("native SignChangePubKey returned no message/tx info")
    return int(result.txType), tx_info_str, message_to_sign


# A payload source yields ``(tx_type, tx_info_json_str, message_to_sign)`` built inside
# the isolated signer, bound to its OWN custodied key. It takes no public key — the
# signer registers only its own key — so a caller can never inject someone else's key.
PayloadSource = Callable[[], Tuple[int, str, str]]


def external_sign_change_pub_key(
    payload_source: PayloadSource,
    sign_digest: Callable[[bytes], bytes],
) -> str:
    """Owner-sign a ChangePubKey registration with an EXTERNAL raw-hash signer.

    The registration payload is obtained from ``payload_source`` — the isolated
    signer's ``/v1/change-pub-key-payload`` endpoint, which builds it bound to the REAL
    custodied key being registered. This function NEVER builds the payload from a
    locally generated throwaway key (that would sign the L2 ``Sig`` with a discarded key
    and be rejected by the venue). It computes the EIP-191 digest of the returned
    ``message_to_sign``, delegates the L1 signature to ``sign_digest`` (Privy's
    ``secp256k1_sign`` in production; eth_keys in the KAT), normalises ``v``, injects
    ``L1Sig`` into ``tx_info``, and returns the serialized ``tx_info`` JSON.

    ``sign_digest`` receives the raw 32-byte digest and MUST return a 65-byte
    ``r||s||v`` signature. The L1 owner private key never enters this process. This
    returns the serialized owner-signed tx for the submit port; nothing is submitted
    here. Split custody: the signer alone cannot supply the owner's L1 signature, and
    this function alone cannot build the L2-signed payload.
    """
    _tx_type, tx_info_str, message_to_sign = payload_source()
    if not isinstance(message_to_sign, str) or not message_to_sign:
        raise SignerBoundaryError("payload source returned no message_to_sign")
    if not isinstance(tx_info_str, str) or not tx_info_str:
        raise SignerBoundaryError("payload source returned no tx_info")

    digest = eip191_digest(message_to_sign)
    raw_sig = sign_digest(digest)
    l1_sig = _normalize_l1_sig(raw_sig)

    tx_info = json.loads(tx_info_str)
    if not isinstance(tx_info, dict):
        raise SignerBoundaryError("native tx_info is not a JSON object")
    tx_info["L1Sig"] = l1_sig
    return json.dumps(tx_info)


__all__ = [
    "CHANGE_PUB_KEY_TX_TYPE",
    "PayloadSource",
    "eip191_digest",
    "inspect_change_pub_key_message",
    "external_sign_change_pub_key",
]
