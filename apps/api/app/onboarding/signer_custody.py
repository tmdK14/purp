"""Read-only, fail-closed client for the private signer's custody status.

Testnet-only. GETs the signer's ``/readiness`` endpoint and returns a SANITIZED
custody view for the onboarding control plane. This module NEVER submits or
mutates anything.

Security contract:

* The signer's ``/readiness`` NEVER exposes the KEK, ciphertext, wrapped DEK, or
  the private key -- it returns a sanitized ``custody`` block of booleans and
  identifiers only. This client additionally copies ONLY an explicit allowlist
  of fields out of that block, so a future/misbehaving signer that added a
  forbidden field could not leak it through here.
* This function FAILS CLOSED on any error (connection error, timeout, non-200,
  invalid JSON, missing/malformed readiness): it returns an "unreachable" view
  and NEVER raises into the caller.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

import httpx

# Only these fields are ever copied out of the readiness ``custody`` block. Any
# other key (including anything secret-shaped) is ignored by construction.
_CUSTODY_PASSTHROUGH_FIELDS = (
    "durable_enabled",
    "volume_present",
    "kek_present",
    "encrypted_key_present",
    "format_version",
    "storage_backend",
    "kek_id",
)

# Defense-in-depth: names that must NEVER appear as keys in the returned view.
# The output keys are a fixed allowlist, so this can only ever be a no-op -- it
# exists to make that guarantee an enforced invariant rather than a convention.
_FORBIDDEN_FIELD_NAMES = frozenset(
    {
        "wrapped_dek",
        "secret",
        "private",
        "private_key",
        "kek",
        "ciphertext",
        "encrypted_key",
        "dek",
        "mnemonic",
        "seed",
    }
)


def _base_view(*, reachable: bool, custody_health: str) -> dict:
    """The full sanitized shape with every custody field defaulted to None/[].

    Callers overwrite the passthrough fields only on the healthy path.
    """
    view: dict[str, Any] = {
        "reachable": reachable,
        "custody_health": custody_health,
        "durable_enabled": None,
        "volume_present": None,
        "kek_present": None,
        "encrypted_key_present": None,
        "format_version": None,
        "storage_backend": None,
        "kek_id": None,
        "key_fingerprints": [],
    }
    return view


def _unreachable_view() -> dict:
    return _base_view(reachable=False, custody_health="unreachable")


def _default_transport(url: str, timeout: float) -> httpx.Response:
    """Real network path: a plain synchronous GET.

    Returns the ``httpx.Response`` so the caller inspects ``status_code`` and
    calls ``.json()`` under the shared error handling. Injectable for tests.
    """
    return httpx.get(url, timeout=timeout)


def fetch_signer_custody_status(
    *,
    signer_base_url: str,
    transport: Optional[Callable[[str, float], Any]] = None,
    timeout: float = 5.0,
) -> dict:
    """Fetch and sanitize the private signer's custody status.

    Args:
        signer_base_url: Base URL of the private signer service (the caller
            supplies this from the existing app config; this module invents no
            new env var).
        transport: Optional injectable callable ``transport(url, timeout)`` used
            in place of the real HTTP GET. It may return either the already
            parsed readiness ``dict`` (treated as a 200 response body) or a
            response-like object exposing ``status_code`` and ``json()``. Any
            exception it raises is treated as an unreachable signer.
        timeout: Per-request timeout in seconds.

    Returns:
        A sanitized custody view dict. On success::

            {
              "reachable": True,
              "custody_health": "healthy" | "unavailable",
              "durable_enabled": bool | None,
              "volume_present": bool | None,
              "kek_present": bool | None,
              "encrypted_key_present": bool | None,
              "format_version": <version> | None,
              "storage_backend": str | None,
              "kek_id": str | None,
              "key_fingerprints": list,
            }

        ``custody_health`` is ``"unavailable"`` (with the custody fields None/[])
        when the signer is reachable but predates the ``custody`` block. On ANY
        error the view is the fail-closed ``"unreachable"`` shape.
    """
    call = transport if transport is not None else _default_transport
    url = f"{signer_base_url.rstrip('/')}/readiness"

    try:
        raw = call(url, timeout)
        readiness = _extract_readiness(raw)
    except Exception:
        # Fail closed on EVERYTHING: connection error, timeout, non-200 (via
        # raise_for_status in the real path), invalid JSON, or any unexpected
        # error. Never raise into the caller; never log a value.
        return _unreachable_view()

    if readiness is None or not isinstance(readiness, dict):
        return _unreachable_view()

    custody = readiness.get("custody")
    if not isinstance(custody, dict):
        # Reachable, but an older signer without the sanitized custody block.
        return _base_view(reachable=True, custody_health="unavailable")

    view = _base_view(reachable=True, custody_health="healthy")
    for field in _CUSTODY_PASSTHROUGH_FIELDS:
        view[field] = custody.get(field)
    fingerprints = custody.get("key_fingerprints")
    view["key_fingerprints"] = list(fingerprints) if isinstance(fingerprints, list) else []

    # Enforced invariant: no forbidden key name is ever present in the output.
    assert not (_FORBIDDEN_FIELD_NAMES & view.keys())
    return view


def _extract_readiness(raw: Any) -> Optional[dict]:
    """Normalize a transport result into the readiness ``dict``.

    Accepts either a parsed dict (200 body) or a response-like object with
    ``status_code`` and ``json()``. Non-200 responses and non-dict payloads
    yield ``None`` (which the caller maps to the unreachable view). ``.json()``
    is allowed to raise -- the caller catches it as a fail-closed error.
    """
    if isinstance(raw, dict):
        return raw
    status_code = getattr(raw, "status_code", None)
    if status_code is not None and status_code != 200:
        return None
    json_method = getattr(raw, "json", None)
    if callable(json_method):
        return json_method()
    return None
