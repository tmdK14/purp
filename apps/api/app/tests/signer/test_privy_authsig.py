"""Plan 6 — authorization-signature known-answer / roundtrip tests.

The signature is produced with a locally-generated P-256 key and verified with
the matching public key over the same RFC 8785 canonical bytes.
"""
from __future__ import annotations

import base64

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.signer.privy.authsig import (
    authorization_public_key_b64,
    build_authorization_payload,
    canonicalize_json,
    generate_authorization_signature,
)


def _wallet_auth_key() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    der = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return "wallet-auth:" + base64.b64encode(der).decode("ascii")


def test_signature_verifies_against_derived_public_key():
    auth_key = _wallet_auth_key()
    method, url = "POST", "https://api.privy.io/v1/wallets/wlt_1/rpc"
    body = {"method": "secp256k1_sign", "params": {"hash": "0x" + "ab" * 32}}
    app_id = "app-xyz"

    sig_b64 = generate_authorization_signature(
        auth_private_key=auth_key, method=method, url=url, body=body, app_id=app_id
    )
    der_sig = base64.b64decode(sig_b64)

    # Re-derive the canonical bytes exactly as the signer did.
    payload = build_authorization_payload(
        method=method, url=url, body=body, app_id=app_id
    )
    canonical = canonicalize_json(payload)

    pub_der = base64.b64decode(authorization_public_key_b64(auth_key))
    public_key = serialization.load_der_public_key(pub_der)

    # Verifies -> no exception raised.
    public_key.verify(der_sig, canonical, ec.ECDSA(hashes.SHA256()))

    # Sanity: a tampered payload must NOT verify.
    with pytest.raises(InvalidSignature):
        public_key.verify(der_sig, canonical + b"x", ec.ECDSA(hashes.SHA256()))


def test_canonicalization_is_stable_and_sorted():
    payload = build_authorization_payload(
        method="POST",
        url="https://api.privy.io/v1/wallets",
        body={"chain_type": "ethereum"},
        app_id="app-1",
    )
    canonical = canonicalize_json(payload)
    assert canonical == (
        b'{"body":{"chain_type":"ethereum"},'
        b'"headers":{"privy-app-id":"app-1"},'
        b'"method":"POST",'
        b'"url":"https://api.privy.io/v1/wallets",'
        b'"version":1}'
    )
