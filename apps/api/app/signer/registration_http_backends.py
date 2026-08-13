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

import httpx

from ..venues.lighter.endpoint_profile import endpoint_profile
from .lighter_boundary import SignerBoundaryError
from .lighter_changepubkey import CHANGE_PUB_KEY_TX_TYPE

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


class SignerChangePubKeyHttpBackend:
    """ChangePubKey payload source calling the signer's ``/v1/change-pub-key-payload``.

    The registration payload MUST be built where the private key lives — inside the
    isolated signer, bound to the REAL custodied key being registered — because the
    native ``SignChangePubKey`` signs the L2 ``Sig`` with the bound key. This backend
    therefore fetches ``(tx_type, tx_info, message_to_sign)`` from the signer (auth:
    ``X-Internal-Token``) and never builds it locally. It sends NO public key: the
    signer registers only its OWN custodied key for the slot.

    Bound to a single ``(account_index, api_key_index, nonce)`` at construction so it
    satisfies the no-arg ``fetch_payload()`` protocol the owner-wallet injects. Errors
    (non-2xx, malformed, or transport) raise a sanitized :class:`SignerBoundaryError`
    with NO token or payload material in the message.
    """

    _PATH = "/v1/change-pub-key-payload"

    def __init__(
        self,
        *,
        base_url: str,
        internal_token: str,
        account_index: int,
        api_key_index: int,
        nonce: int,
        skip_nonce: int = 0,
        timeout: float = 10.0,
        http_post: Optional[HttpPost] = None,
    ) -> None:
        if not base_url or not internal_token:
            # Fail closed: without a signer URL or the internal token we cannot (and
            # must not) attempt to build a registration payload.
            raise SignerBoundaryError(
                "signer change-pub-key backend requires base_url and internal token"
            )
        self._base_url = base_url.rstrip("/")
        self._token = internal_token
        self._account_index = int(account_index)
        self._api_key_index = int(api_key_index)
        self._nonce = int(nonce)
        self._skip_nonce = int(skip_nonce)
        self._timeout = float(timeout)
        self._post: HttpPost = http_post or _default_http_post

    def fetch_payload(self) -> "tuple[int, str, str]":
        url = self._base_url + self._PATH
        body = {
            "account_index": self._account_index,
            "api_key_index": self._api_key_index,
            "nonce": self._nonce,
            "skip_nonce": self._skip_nonce,
        }
        headers = {"X-Internal-Token": self._token}
        status, parsed = self._post(url, body, headers, self._timeout)
        if status != 200 or not isinstance(parsed, dict):
            raise SignerBoundaryError(
                f"signer change-pub-key failed (status {status})"
            )
        # The response must carry public material only — never a private key.
        _assert_public_only(parsed, label="signer-change-pub-key-response")
        tx_type = parsed.get("tx_type")
        tx_info = parsed.get("tx_info")
        message_to_sign = parsed.get("message_to_sign")
        if isinstance(tx_type, bool) or not isinstance(tx_type, int):
            raise SignerBoundaryError(
                "signer change-pub-key response missing integer tx_type"
            )
        if not isinstance(tx_info, str) or not tx_info:
            raise SignerBoundaryError(
                "signer change-pub-key response missing tx_info"
            )
        if not isinstance(message_to_sign, str) or not message_to_sign:
            raise SignerBoundaryError(
                "signer change-pub-key response missing message_to_sign"
            )
        return tx_type, tx_info, message_to_sign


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


# A pluggable httpx client factory so the venue backend is fully injectable in
# tests (an ``httpx.Client`` bound to an ``httpx.MockTransport``) and never opens a
# real socket at import or construction time.
HttpxClientFactory = Callable[[], httpx.Client]

# Venue REST paths (Robinhood-Lighter). Resolved against the environment's api_url.
_SEND_TX_PATH = "/api/v1/sendTx"
_NEXT_NONCE_PATH = "/api/v1/nextNonce"

# Lighter wraps every response in ``{"code": N, "message": ...}``; code 200 is OK.
_VENUE_OK_CODE = 200

# Where the serialized owner-signed ``tx_info`` string lives inside the signed_tx
# structure produced upstream (PrivyChangePubKeyOwnerWallet.register_api_key returns
# the serialized ChangePubKey tx, which the owner-signing adapter stores as
# ``owner_ref``). Fallback keys keep the extractor robust to naming.
_TX_INFO_KEYS = ("owner_ref", "tx_info", "serialized_tx")


def _resolve_base_url(environment: str) -> Optional[str]:
    """Return the venue api_url for ``environment`` or ``None`` (never raise).

    Used by :meth:`LighterRegistrationSubmitBackend.is_available`, which must never
    raise: an unknown/misconfigured environment simply yields an unavailable backend.
    """
    try:
        return endpoint_profile(environment).api_url.rstrip("/")
    except Exception:  # noqa: BLE001 - any resolution failure means "not configured"
        return None


def _extract_tx_info(signed_tx: Any) -> str:
    """Pull the serialized ``tx_info`` string out of the signed_tx structure.

    Fail-closed and sanitized: on a missing/blank field this raises WITHOUT echoing
    the signed_tx contents (which carry the L1 signature) into the message.
    """
    if not isinstance(signed_tx, dict):
        raise SignerBoundaryError("registration submit requires a signed_tx mapping")
    for key in _TX_INFO_KEYS:
        value = signed_tx.get(key)
        if isinstance(value, str) and value:
            return value
    raise SignerBoundaryError(
        "registration submit found no serialized tx_info in signed_tx "
        f"(expected one of {list(_TX_INFO_KEYS)})"
    )


def _venue_code(parsed: Any) -> Optional[int]:
    """Best-effort extraction of the venue ``code`` field, or ``None`` if absent."""
    if isinstance(parsed, dict):
        code = parsed.get("code")
        if isinstance(code, bool):  # bool is an int subclass; reject it explicitly
            return None
        if isinstance(code, int):
            return code
    return None


class LighterRegistrationSubmitBackend:
    """REAL submit backend: POSTs an owner-signed ChangePubKey to the venue.

    Satisfies the same ``RegistrationSubmissionBackend`` protocol as
    :class:`DisabledRegistrationSubmitBackend` (``is_available`` + ``submit``). The
    serialized owner-signed ``tx_info`` string is produced upstream and passed in via
    ``signed_tx``; this backend only transmits it form-encoded to ``/api/v1/sendTx``
    with ``tx_type = CHANGE_PUB_KEY_TX_TYPE`` and returns the venue ``tx_hash``.

    Fully injectable and side-effect-free at import/construction: the caller supplies
    an ``httpx.Client`` (or a factory) so tests drive it with an ``httpx.MockTransport``
    and never touch the network. Errors are surfaced as :class:`SignerBoundaryError`
    with sanitized messages — status codes, venue codes, and reasons only, NEVER the
    tx_info, signature, or any private material.
    """

    def __init__(
        self,
        *,
        environment: str,
        client: Optional[httpx.Client] = None,
        client_factory: Optional[HttpxClientFactory] = None,
        timeout: float = 10.0,
    ) -> None:
        if client is not None and client_factory is not None:
            raise SignerBoundaryError(
                "provide either an httpx client OR a client factory, not both"
            )
        self._environment = environment
        self._client = client
        self._client_factory = client_factory
        self._timeout = float(timeout)
        # Resolved once; ``None`` marks an unconfigured/unknown environment.
        self._base_url = _resolve_base_url(environment)

    # ----------------------------------------------------------------- #
    # Availability
    # ----------------------------------------------------------------- #
    def is_available(self) -> bool:
        """True only when a transport is present AND the env resolves. Never raises."""
        try:
            has_transport = self._client is not None or self._client_factory is not None
            return bool(has_transport and self._base_url)
        except Exception:  # noqa: BLE001 - availability probing must never raise
            return False

    # ----------------------------------------------------------------- #
    # HTTP plumbing
    # ----------------------------------------------------------------- #
    def _acquire_client(self) -> "tuple[httpx.Client, bool]":
        """Return ``(client, owned)``; ``owned`` clients are closed by the caller."""
        if self._client is not None:
            return self._client, False
        if self._client_factory is not None:
            return self._client_factory(), True
        raise SignerBoundaryError("registration submit backend has no http client")

    def _request(self, method: str, path: str, **kwargs: Any) -> "tuple[int, Any]":
        """Issue a request and return ``(status_code, parsed_json|None)``, sanitized.

        Transport/timeout failures are re-raised as :class:`SignerBoundaryError` with
        only the exception TYPE name — never the URL query, body, or tx material.
        """
        if not self._base_url:
            raise SignerBoundaryError(
                f"lighter venue unavailable for environment {self._environment!r}"
            )
        url = self._base_url + path
        client, owned = self._acquire_client()
        try:
            response = client.request(method, url, timeout=self._timeout, **kwargs)
        except httpx.TimeoutException as exc:
            raise SignerBoundaryError(
                f"lighter venue request timed out: {type(exc).__name__}"
            ) from exc
        except httpx.HTTPError as exc:  # transport/connection/protocol errors
            raise SignerBoundaryError(
                f"lighter venue transport error: {type(exc).__name__}"
            ) from exc
        finally:
            if owned:
                client.close()
        try:
            parsed: Any = response.json()
        except ValueError:
            parsed = None
        return response.status_code, parsed

    # ----------------------------------------------------------------- #
    # Submit
    # ----------------------------------------------------------------- #
    def submit(self, *, operation: str, signed_tx: dict) -> str:
        """POST the owner-signed ChangePubKey and return the venue ``tx_hash``."""
        if not self.is_available():
            raise SignerBoundaryError("lighter registration submit unavailable (fail closed)")
        # Defense-in-depth self-audit: reject any private-material-shaped key before
        # touching the wire (the adapter already audits, but the backend re-checks).
        _assert_public_only(signed_tx, label="submit-signed-tx")

        tx_info = _extract_tx_info(signed_tx)
        form = {"tx_type": int(CHANGE_PUB_KEY_TX_TYPE), "tx_info": tx_info}

        status, parsed = self._request("POST", _SEND_TX_PATH, data=form)
        if status < 200 or status >= 300:
            raise SignerBoundaryError(f"lighter sendTx failed (http {status})")

        code = _venue_code(parsed)
        if code is not None and code != _VENUE_OK_CODE:
            raise SignerBoundaryError(f"lighter sendTx rejected (venue code {code})")
        if not isinstance(parsed, dict):
            raise SignerBoundaryError("lighter sendTx returned a malformed response")

        tx_hash = parsed.get("tx_hash")
        if not isinstance(tx_hash, str) or not tx_hash:
            raise SignerBoundaryError("lighter sendTx response missing tx_hash")
        # The returned id must never look like private material.
        _assert_public_only({"tx_hash": tx_hash}, label="sendTx-tx_hash")
        return tx_hash

    # ----------------------------------------------------------------- #
    # Nonce resolution
    # ----------------------------------------------------------------- #
    def resolve_next_nonce(self, *, account_index: int, api_key_index: int) -> int:
        """Return the next nonce for ``(account_index, api_key_index)``. Fail-closed.

        Never defaults to 0: a wrong nonce yields a rejected or mis-ordered tx, so any
        failure raises :class:`SignerBoundaryError` with a sanitized message.
        """
        if not self.is_available():
            raise SignerBoundaryError("lighter nonce lookup unavailable (fail closed)")
        params = {
            "account_index": int(account_index),
            "api_key_index": int(api_key_index),
        }
        status, parsed = self._request("GET", _NEXT_NONCE_PATH, params=params)
        if status < 200 or status >= 300:
            raise SignerBoundaryError(f"lighter nextNonce failed (http {status})")

        code = _venue_code(parsed)
        if code is not None and code != _VENUE_OK_CODE:
            raise SignerBoundaryError(f"lighter nextNonce rejected (venue code {code})")
        if not isinstance(parsed, dict):
            raise SignerBoundaryError("lighter nextNonce returned a malformed response")

        nonce = parsed.get("nonce")
        if isinstance(nonce, bool) or not isinstance(nonce, int):
            raise SignerBoundaryError("lighter nextNonce response missing integer nonce")
        return nonce


__all__ = [
    "HttpPost",
    "HttpxClientFactory",
    "SignerKeygenHttpBackend",
    "SignerChangePubKeyHttpBackend",
    "DisabledRegistrationSubmitBackend",
    "LighterRegistrationSubmitBackend",
]
