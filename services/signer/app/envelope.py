"""Venue-credential envelope encryption (Plan 3, Decision B).

Design:
1. one symmetric KMS key per environment (the KEK, held only in KMS);
2. a fresh per-credential DEK (AES-256);
3. AES-GCM encryption of the Lighter private key under the DEK;
4. the encrypted DEK is stored with the wrapped credential;
5. the KMS wrap of the DEK binds an encryption context: environment, agent id,
   subaccount index, credential version, signer-policy version;
6. plaintext DEK and private key exist only transiently, during signing;
7. no plaintext is ever returned in the :class:`WrappedCredential` record.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, fields
from typing import Mapping

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.kms import KmsPort


@dataclass(frozen=True, slots=True)
class EncryptionContext:
    """The binding for a wrapped credential. Both KMS and AES-GCM authenticate it."""

    environment: str
    agent_id: str
    subaccount_index: int
    credential_version: int
    signer_policy_version: int

    def as_map(self) -> dict[str, str]:
        return {
            "environment": self.environment,
            "agent_id": self.agent_id,
            "subaccount_index": str(self.subaccount_index),
            "credential_version": str(self.credential_version),
            "signer_policy_version": str(self.signer_policy_version),
        }

    def hash(self) -> str:
        body = json.dumps(self.as_map(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class WrappedCredential:
    """Persistable wrapped credential. Contains NO plaintext key material."""

    credential_ciphertext: bytes
    encrypted_dek: bytes
    nonce: bytes
    kms_key_name: str
    context_hash: str
    credential_version: int


def wrap_credential(
    private_key_hex: str, *, kms: KmsPort, context: EncryptionContext
) -> WrappedCredential:
    """Encrypt a venue private key under a fresh KMS-wrapped DEK."""
    dek = os.urandom(32)
    nonce = os.urandom(12)
    aad = context.hash().encode("utf-8")
    ciphertext = AESGCM(dek).encrypt(nonce, private_key_hex.encode("utf-8"), aad)
    encrypted_dek = kms.encrypt(dek, encryption_context=context.as_map())
    # Best-effort drop of the plaintext DEK reference.
    del dek
    return WrappedCredential(
        credential_ciphertext=ciphertext,
        encrypted_dek=encrypted_dek,
        nonce=nonce,
        kms_key_name=kms.key_name(),
        context_hash=context.hash(),
        credential_version=context.credential_version,
    )


def unwrap_credential(
    wrapped: WrappedCredential, *, kms: KmsPort, context: EncryptionContext
) -> str:
    """Recover the venue private key. Returns plaintext for immediate, transient use.

    Fails if the provided context does not match the record's ``context_hash``
    (checked before any KMS call), or if KMS/AES-GCM authentication fails under
    the context (wrong environment/agent/subaccount/version).
    """
    if wrapped.context_hash != context.hash():
        raise ValueError("encryption-context hash mismatch; refusing to unwrap")
    dek = kms.decrypt(wrapped.encrypted_dek, encryption_context=context.as_map())
    aad = context.hash().encode("utf-8")
    plaintext = AESGCM(dek).decrypt(wrapped.nonce, wrapped.credential_ciphertext, aad)
    del dek
    return plaintext.decode("utf-8")
