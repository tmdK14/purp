"""Envelope encryption for venue credentials (Plan 3).

KMS wraps a per-agent DEK; the DEK AES-GCM-encrypts the Lighter private key.
Both the KMS unwrap and the AES-GCM decryption are bound to the same encryption
context (environment, agent, subaccount, credential version, signer-policy
version), so a wrapped credential cannot be unwrapped under any other binding.
No plaintext is ever persisted.
"""
from __future__ import annotations

import pytest

from app.envelope import (
    EncryptionContext,
    WrappedCredential,
    unwrap_credential,
    wrap_credential,
)
from app.kms import KmsUnavailable, LocalTestKmsPort, UnavailableKmsPort

# A synthetic (non-real) Lighter private key hex for tests.
_PRIV = "0f" * 32


def _ctx(**over) -> EncryptionContext:
    base = dict(
        environment="testnet", agent_id="agent-1", subaccount_index=11,
        credential_version=1, signer_policy_version=1,
    )
    base.update(over)
    return EncryptionContext(**base)


def test_wrap_then_unwrap_roundtrips_under_same_context():
    kms = LocalTestKmsPort.for_tests()
    ctx = _ctx()
    wrapped = wrap_credential(_PRIV, kms=kms, context=ctx)
    assert isinstance(wrapped, WrappedCredential)
    assert unwrap_credential(wrapped, kms=kms, context=ctx) == _PRIV


def test_wrapped_record_contains_no_plaintext():
    kms = LocalTestKmsPort.for_tests()
    wrapped = wrap_credential(_PRIV, kms=kms, context=_ctx())
    blob = f"{wrapped.credential_ciphertext!r}{wrapped.encrypted_dek!r}{wrapped.nonce!r}"
    assert _PRIV not in blob
    # The record exposes only ciphertext/DEK/nonce/kms key/context hash/version.
    for field in ("credential_ciphertext", "encrypted_dek", "nonce",
                  "kms_key_name", "context_hash", "credential_version"):
        assert hasattr(wrapped, field)
    for forbidden in ("private_key", "plaintext", "dek", "raw"):
        assert not hasattr(wrapped, forbidden)


def test_unwrap_fails_under_wrong_context():
    kms = LocalTestKmsPort.for_tests()
    wrapped = wrap_credential(_PRIV, kms=kms, context=_ctx())
    for wrong in (
        _ctx(agent_id="agent-2"),
        _ctx(subaccount_index=22),
        _ctx(environment="mainnet"),
        _ctx(credential_version=2),
        _ctx(signer_policy_version=2),
    ):
        with pytest.raises(Exception):
            unwrap_credential(wrapped, kms=kms, context=wrong)


def test_context_hash_binds_the_record():
    kms = LocalTestKmsPort.for_tests()
    wrapped = wrap_credential(_PRIV, kms=kms, context=_ctx())
    # Tampering the stored context hash is detected before any KMS call.
    tampered = WrappedCredential(
        credential_ciphertext=wrapped.credential_ciphertext,
        encrypted_dek=wrapped.encrypted_dek,
        nonce=wrapped.nonce,
        kms_key_name=wrapped.kms_key_name,
        context_hash="0" * 64,
        credential_version=wrapped.credential_version,
    )
    with pytest.raises(ValueError):
        unwrap_credential(tampered, kms=kms, context=_ctx())


def test_production_kms_default_fails_closed():
    with pytest.raises(KmsUnavailable):
        UnavailableKmsPort().encrypt(b"x", encryption_context={"a": "b"})
    with pytest.raises(KmsUnavailable):
        UnavailableKmsPort().decrypt(b"x", encryption_context={"a": "b"})


def test_two_wraps_use_distinct_deks_and_nonces():
    kms = LocalTestKmsPort.for_tests()
    a = wrap_credential(_PRIV, kms=kms, context=_ctx())
    b = wrap_credential(_PRIV, kms=kms, context=_ctx())
    # Fresh DEK + nonce each time -> different ciphertext for the same input.
    assert a.credential_ciphertext != b.credential_ciphertext
    assert a.nonce != b.nonce
