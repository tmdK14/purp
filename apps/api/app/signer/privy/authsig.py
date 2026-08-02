"""Privy authorization-signature helper (Plan 6).

Wallets that carry an owner / additional-signer authorization key require a
``privy-authorization-signature`` request header. The signature is an ECDSA
(P-256 / SHA-256) signature over the RFC 8785 (JCS) canonicalization of a small
request-describing payload, produced with the backend authorization *private*
key.

The private key never leaves this process and is never logged, returned, or
placed in an exception. Only the derived signature (or, for tests, the public
key) is exposed.
"""
from __future__ import annotations

import base64
import json

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

_WALLET_AUTH_PREFIX = "wallet-auth:"


def _load_auth_private_key(auth_private_key: str) -> ec.EllipticCurvePrivateKey:
    """Parse a ``wallet-auth:<base64 DER PKCS8 secp256r1>`` key string.

    Raises ``ValueError`` on any malformed / non-secp256r1 input. The error text
    never contains the key material.
    """
    raw = (auth_private_key or "").strip()
    if raw.startswith(_WALLET_AUTH_PREFIX):
        raw = raw[len(_WALLET_AUTH_PREFIX):]
    try:
        der = base64.b64decode(raw, validate=True)
        key = serialization.load_der_private_key(der, password=None)
    except Exception as exc:  # noqa: BLE001 - normalize to ValueError w/o secret
        raise ValueError("authorization key is not a valid DER PKCS8 private key") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
        key.curve, ec.SECP256R1
    ):
        raise ValueError("authorization key is not a secp256r1 EC private key")
    return key


def canonicalize_json(payload: dict) -> bytes:
    """RFC 8785 (JCS) canonical bytes for the authorization payload.

    Keys in the authorization payload are simple ASCII, so sorted-key,
    minimal-separator ``json.dumps`` matches JCS for our inputs.
    """
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def build_authorization_payload(*, method: str, url: str, body: dict | None, app_id: str) -> dict:
    """Construct the canonical payload Privy signs over."""
    return {
        "version": 1,
        "method": method,
        "url": url,
        "body": body,
        "headers": {"privy-app-id": app_id},
    }


def generate_authorization_signature(
    *, auth_private_key: str, method: str, url: str, body: dict | None, app_id: str
) -> str:
    """Return the base64 DER ECDSA(P-256/SHA-256) authorization signature."""
    key = _load_auth_private_key(auth_private_key)
    payload = build_authorization_payload(method=method, url=url, body=body, app_id=app_id)
    der_sig = key.sign(canonicalize_json(payload), ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(der_sig).decode("ascii")


def authorization_public_key_b64(auth_private_key: str) -> str:
    """Return the base64 DER (SubjectPublicKeyInfo) public key for verification."""
    key = _load_auth_private_key(auth_private_key)
    der = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return base64.b64encode(der).decode("ascii")


__all__ = [
    "generate_authorization_signature",
    "authorization_public_key_b64",
    "build_authorization_payload",
    "canonicalize_json",
]
