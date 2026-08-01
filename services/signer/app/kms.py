"""KMS port for envelope encryption (Plan 3, Decision A/B).

The production binding is Google Cloud KMS (symmetric key per environment, the
KEK never leaves KMS). The port is fail-closed by default; a local AES-GCM
implementation is provided **for tests/dev only** and refuses to run in
production. Encryption operations are bound to an authenticated encryption
context so ciphertext cannot be decrypted under a different binding.
"""
from __future__ import annotations

import json
import os
from typing import Mapping, Protocol, runtime_checkable

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class KmsUnavailable(Exception):
    """No KMS is available; wrapping/unwrapping must not proceed (fail closed)."""


def _aad(encryption_context: Mapping[str, str]) -> bytes:
    """Deterministic bytes for the authenticated encryption context."""
    return json.dumps(
        {str(k): str(v) for k, v in encryption_context.items()},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


@runtime_checkable
class KmsPort(Protocol):
    """Wraps/unwraps a data-encryption key. Binds to an encryption context."""

    def encrypt(self, plaintext: bytes, *, encryption_context: Mapping[str, str]) -> bytes: ...

    def decrypt(self, ciphertext: bytes, *, encryption_context: Mapping[str, str]) -> bytes: ...

    def key_name(self) -> str: ...


class UnavailableKmsPort:
    """Production default: refuses every KMS operation (fail closed)."""

    def encrypt(self, plaintext: bytes, *, encryption_context: Mapping[str, str]) -> bytes:
        raise KmsUnavailable("no KMS configured; refusing to wrap a credential")

    def decrypt(self, ciphertext: bytes, *, encryption_context: Mapping[str, str]) -> bytes:
        raise KmsUnavailable("no KMS configured; refusing to unwrap a credential")

    def key_name(self) -> str:
        return "unavailable"


class LocalTestKmsPort:
    """AES-GCM KMS stand-in for tests/dev ONLY. Never for production.

    Mirrors GCP KMS behavior: encrypt/decrypt bind to the authenticated
    encryption context (as AES-GCM AAD), so a wrong context fails to decrypt.
    Construct via :meth:`for_tests` so it is obvious in code review that this is
    not a production KMS.
    """

    _KEY_NAME = "local-test-kms/keys/dev-only"

    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("master_key must be 32 bytes")
        self._aesgcm = AESGCM(master_key)

    @classmethod
    def for_tests(cls) -> "LocalTestKmsPort":
        return cls(os.urandom(32))

    def encrypt(self, plaintext: bytes, *, encryption_context: Mapping[str, str]) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aesgcm.encrypt(nonce, plaintext, _aad(encryption_context))

    def decrypt(self, ciphertext: bytes, *, encryption_context: Mapping[str, str]) -> bytes:
        nonce, body = ciphertext[:12], ciphertext[12:]
        return self._aesgcm.decrypt(nonce, body, _aad(encryption_context))

    def key_name(self) -> str:
        return self._KEY_NAME


class GcpKmsPort:
    """Google Cloud KMS binding (Plan 3 Decision A).

    Uses a symmetric Cloud KMS key; the KEK never leaves KMS. The encryption
    context is passed as ``additional_authenticated_data`` so a ciphertext is
    bound to (environment, agent, subaccount, credential version, policy
    version). The ``google-cloud-kms`` dependency is imported lazily so the
    package installs in environments without it; instantiating without the
    dependency fails closed.
    """

    def __init__(self, key_name: str) -> None:
        try:
            from google.cloud import kms  # type: ignore
        except Exception as exc:  # pragma: no cover - deployment-only path
            raise KmsUnavailable(
                "google-cloud-kms is not installed; cannot use GcpKmsPort"
            ) from exc
        self._kms = kms
        self._client = kms.KeyManagementServiceClient()
        self._key_name = key_name

    def encrypt(self, plaintext: bytes, *, encryption_context: Mapping[str, str]) -> bytes:  # pragma: no cover - deployment-only
        resp = self._client.encrypt(
            request={
                "name": self._key_name,
                "plaintext": plaintext,
                "additional_authenticated_data": _aad(encryption_context),
            }
        )
        return resp.ciphertext

    def decrypt(self, ciphertext: bytes, *, encryption_context: Mapping[str, str]) -> bytes:  # pragma: no cover - deployment-only
        resp = self._client.decrypt(
            request={
                "name": self._key_name,
                "ciphertext": ciphertext,
                "additional_authenticated_data": _aad(encryption_context),
            }
        )
        return resp.plaintext

    def key_name(self) -> str:  # pragma: no cover - deployment-only
        return self._key_name
