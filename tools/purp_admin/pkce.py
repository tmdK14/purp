"""PKCE (S256) and login ``state`` generation for the admin loopback login.

Task 4's server-side design (see ``app/v1/admin_login.py``): the loopback
redirect the browser sends back carries only ``?code=`` -- the CLI generates
and holds its own ``state`` locally, submits only its SHA-256 hash at
``POST /auth/admin/login-requests``, and only reveals the plaintext ``state``
(and PKCE ``code_verifier``) at the final ``POST /auth/admin/exchange`` call.

Neither the raw ``state`` nor the PKCE ``code_verifier`` is ever logged by
this module -- it has no logging calls at all, by design.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass

PKCE_METHOD = "S256"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def generate_state() -> str:
    """A fresh, random, high-entropy login ``state``, one per login attempt."""
    return secrets.token_urlsafe(32)


def hash_state(state: str) -> str:
    """The SHA-256 hex digest submitted to ``login-requests`` in place of
    the plaintext ``state`` (which is never sent until ``exchange``).
    """
    return hashlib.sha256(state.encode()).hexdigest()


@dataclass(frozen=True)
class PkceChallenge:
    verifier: str
    challenge: str
    method: str = PKCE_METHOD


def generate_pkce() -> PkceChallenge:
    """A fresh PKCE S256 verifier/challenge pair, one per login attempt.

    ``challenge = base64url(sha256(verifier))`` with no padding, matching
    ``app/v1/admin_login.py::exchange``'s own recomputation exactly.
    """
    verifier = secrets.token_urlsafe(64)
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return PkceChallenge(verifier=verifier, challenge=challenge, method=PKCE_METHOD)
