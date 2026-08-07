"""HTTP backends bridging the registration adapters to the isolated signer.

These are the concrete transports the onboarding control plane injects into
:class:`~app.signer.lighter_registration_adapters.SignerKeygenAdapter` and
:class:`~app.signer.lighter_registration_adapters.SignerSubmitAdapter`.

Security posture (fail-closed, testnet-only, split custody):

* The keygen backend calls the isolated signer's PRIVATE ``/v1/generate-api-key``
  endpoint (auth: ``X-Internal-Token``) and returns ONLY ``(public_key,
  fingerprint)``. The Lighter API PRIVATE key is generated and retained inside the
  signer and never crosses this boundary — a response carrying anything that
  looks like private-key material is refused.
* The submit backend is UNAVAILABLE by default. This increment builds the
  onboarding control plane but never submits a real registration transaction, so
  ``is_available()`` returns ``False`` and ``submit(...)`` fails closed. Wiring a
  real submission path is a later, explicitly-authorized increment.

Transport is injected (``http_post``) so tests drive these with a fake signer and
never touch the network.
"""
from __future__ import annotations

import json as _json
from typing import Any, Callable, Optional
from urllib import request as _urlrequest
from urllib.error import HTTPError, URLError

from .lighter_boundary import SignerBoundaryError

# A pluggable POST: (url, json_body, headers, timeout) -> (status_code, parsed_json).
HttpPost = Callable[[str, dict, dict, float], "tuple[int, Any]"]

_FORBIDDEN_KEY_TOKENS = (
    "private",
    "secret",
    "seed",
    "mnemonic",
    "privkey",
    "priv_key",
    "privatekey",
    "export",
)


def _assert_public_only(obj: Any, *, label: str) -> None:
    """Fail-closed if any dict key suggests private-key material crossed the wire."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            lowered = str(key).lower()
            for token in _FORBIDDEN_KEY_TOKENS:
                if token in lowered:
                    raise SignerBoundaryError(
                        f"private key material is not permitted in {label!r} "
                        f"(offending field {key!r})"
                    )
            _assert_public_only(value, label=label)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_public_only(item, label=label)


def _default_http_post(url: str, body: dict, headers: dict, timeout: float) -> "tuple[int, Any]":
    """Minimal stdlib POST (no new deps). Returns (status_code, parsed_json|None)."""
    data = _json.dumps(body).encode("utf-8")
    req = _urlrequest.Request(url, data=data, headers={"content-type": "application/json", **headers})
    try:
        with _urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            try:
                return resp.status, _json.loads(raw)
            except ValueError:
                return resp.status, None
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, _json.loads(raw)
        except ValueError:
            return exc.code, None
    except URLError as exc:  # connection refused / DNS / timeout
        raise SignerBoundaryError(f"signer keygen transport error: {type(exc).__name__}") from exc


class SignerKeygenHttpBackend:
    """Keygen backend calling the isolated signer's ``/v1/generate-api-key``.

    Bound to a single ``(account_index, api_key_index)`` slot at construction so it
    satisfies the no-arg ``KeygenBackend.generate_keypair()`` protocol. Returns only
    ``(public_key, fingerprint)`` — the private key never leaves the signer.
    """

    _PATH = "/v1/generate-api-key"

    def __init__(
        self,
        *,
        base_url: str,
        internal_token: str,
        account_index: int,
        api_key_index: int,
        timeout: float = 10.0,
        http_post: Optional[HttpPost] = None,
    ) -> None:
        if not base_url or not internal_token:
            # Fail closed: without a signer URL or the internal token we cannot
            # (and must not) attempt keygen.
            raise SignerBoundaryError("signer keygen backend requires base_url and internal token")
        self._base_url = base_url.rstrip("/")
        self._token = internal_token
        self._account_index = int(account_index)
        self._api_key_index = int(api_key_index)
        self._timeout = float(timeout)
        self._post: HttpPost = http_post or _default_http_post

    def generate_keypair(self) -> "tuple[str, str]":
        url = self._base_url + self._PATH
        body = {"account_index": self._account_index, "api_key_index": self._api_key_index}
        headers = {"X-Internal-Token": self._token}
        status, parsed = self._post(url, body, headers, self._timeout)
        if status != 200 or not isinstance(parsed, dict):
            raise SignerBoundaryError(f"signer keygen failed (status {status})")
        # The response must carry public material only — never a private key.
        _assert_public_only(parsed, label="signer-keygen-response")
        public_key = parsed.get("public_key")
        fingerprint = parsed.get("fingerprint") or parsed.get("public_key_fingerprint")
        if not isinstance(public_key, str) or not public_key:
            raise SignerBoundaryError("signer keygen response missing public_key")
        if not isinstance(fingerprint, str) or not fingerprint:
            raise SignerBoundaryError("signer keygen response missing fingerprint")
        return public_key, fingerprint


class DisabledRegistrationSubmitBackend:
    """Fail-closed submit backend. This increment never submits a real registration.

    ``is_available()`` is ``False`` so :class:`SignerSubmitAdapter` reports the
    registration flow as ``SUBMISSION_UNAVAILABLE`` and never transmits anything.
    """

    def __init__(self, *, reason: str = "registration submission disabled for this increment") -> None:
        self._reason = reason

    def is_available(self) -> bool:
        return False

    def submit(self, *, operation: str, signed_tx: dict) -> str:
        raise SignerBoundaryError(self._reason)


__all__ = [
    "HttpPost",
    "SignerKeygenHttpBackend",
    "DisabledRegistrationSubmitBackend",
]
