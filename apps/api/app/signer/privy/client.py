"""Privy API client port (Plan 6).

The port abstracts Privy so the signer is unit-testable with a fake. The
production HTTP client (``PrivyHttpClient``) talks to the live Privy REST API
using HTTP Basic auth (app id / app secret), the ``privy-app-id`` header, and —
when an authorization key is configured — a ``privy-authorization-signature``
header. When required secrets are absent the factory returns the fail-closed
``UnavailablePrivyClient`` so signing cannot proceed (Plan 2 default preserved).

No key material is ever returned to Purp; there is deliberately no
``export`` / ``transfer`` / ``withdraw`` method. Only provisioning helpers
(``create_wallet`` / ``get_wallet``) and ``sign_hash`` exist.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

import httpx

from .authsig import generate_authorization_signature
from .config import PrivyConfig, load_privy_config

DEFAULT_BASE_URL = "https://api.privy.io"


class PrivyUnavailable(Exception):
    """Privy is not configured/reachable; signing must not proceed (fail closed)."""


@dataclass(frozen=True, slots=True)
class PrivyWallet:
    """Minimal view of a provisioned Privy wallet. Holds no key material."""

    id: str
    address: str
    chain_type: str


@runtime_checkable
class PrivyClientPort(Protocol):
    def is_available(self) -> bool: ...

    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:
        """Return the wallet's secp256k1 signature over ``hash_hex`` (hex).

        Implementations MUST attach the backend authorization signature and MUST
        be bound to the wallet's Privy policy. There is deliberately no
        ``export_key`` / ``transfer`` / ``withdraw`` method on this port."""
        ...


class UnavailablePrivyClient:
    """Fail-closed default: refuses every operation."""

    def is_available(self) -> bool:
        return False

    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:
        raise PrivyUnavailable("Privy is not configured; cannot sign (fail closed)")


class PrivyHttpClient:
    """Production Privy client. Constructed only from backend secrets; issues the
    real HTTPS calls to Privy. Never logs, returns, or persists key material.

    ``base_url`` and ``transport`` are injectable so tests can drive it with an
    ``httpx.MockTransport`` without touching the network.
    """

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        authorization_private_key: str,
        authorization_key_id: str,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not (
            app_id and app_secret and authorization_private_key and authorization_key_id
        ):
            raise PrivyUnavailable("incomplete Privy configuration")
        self._app_id = app_id
        self._auth_key_id = authorization_key_id
        self._base_url = base_url.rstrip("/")
        # Secrets are held only in memory (name-mangled) for request signing;
        # never logged, never returned, never persisted.
        self.__secret = app_secret
        self.__auth_key = authorization_private_key
        self._http = httpx.Client(
            base_url=self._base_url,
            auth=httpx.BasicAuth(app_id, app_secret),
            transport=transport,
            timeout=30.0,
        )

    @classmethod
    def from_config(
        cls,
        config: PrivyConfig,
        *,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> "PrivyHttpClient":
        return cls(
            app_id=config.app_id,
            app_secret=config.app_secret,
            authorization_private_key=config.authorization_private_key,
            authorization_key_id=config.authorization_key_id,
            base_url=base_url,
            transport=transport,
        )

    def is_available(self) -> bool:
        return True

    # -- internal ---------------------------------------------------------
    def _headers(
        self, *, method: str, path: str, body: dict[str, Any] | None
    ) -> dict[str, str]:
        headers = {"privy-app-id": self._app_id}
        # Always attach the authorization signature when a key is configured; it
        # is harmless for wallets that do not require it.
        headers["privy-authorization-signature"] = generate_authorization_signature(
            auth_private_key=self.__auth_key,
            method=method,
            url=self._base_url + path,
            body=body,
            app_id=self._app_id,
        )
        return headers

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        headers = self._headers(method=method, path=path, body=body)
        try:
            resp = self._http.request(
                method, path, json=body if body is not None else None, headers=headers
            )
        except httpx.HTTPError:  # network/transport failure -> fail closed
            raise PrivyUnavailable(
                f"Privy request failed: transport error on {method} {path}"
            ) from None
        if not (200 <= resp.status_code < 300):
            raise PrivyUnavailable(self._error_message(resp))
        return resp.json()

    @staticmethod
    def _error_message(resp: httpx.Response) -> str:
        """Build a fail-closed error message. Includes HTTP status and Privy
        error ``code`` when present; NEVER any secret value."""
        code = None
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                code = payload.get("code") or payload.get("error")
        except Exception:  # noqa: BLE001 - body may be empty/non-JSON
            code = None
        suffix = f" (code={code})" if code else ""
        return f"Privy request failed: HTTP {resp.status_code}{suffix}"

    # -- provisioning (no funds movement, no key export) ------------------
    def create_wallet(self, *, chain_type: str = "ethereum") -> PrivyWallet:
        """Provision a new Privy wallet (POST /v1/wallets)."""
        data = self._request("POST", "/v1/wallets", {"chain_type": chain_type})
        return PrivyWallet(
            id=data["id"],
            address=data["address"],
            chain_type=data.get("chain_type", chain_type),
        )

    def get_wallet(self, wallet_id: str) -> PrivyWallet:
        """Fetch a wallet by id (GET /v1/wallets/{id})."""
        data = self._request("GET", f"/v1/wallets/{wallet_id}", None)
        return PrivyWallet(
            id=data["id"], address=data["address"], chain_type=data.get("chain_type", "")
        )

    # -- signing ----------------------------------------------------------
    def sign_hash(self, *, wallet_id: str, hash_hex: str, environment: str) -> str:
        """Raw secp256k1 sign of ``hash_hex`` via POST /v1/wallets/{id}/rpc.

        Accepts the hash with or without a ``0x`` prefix; sends it lowercased and
        ``0x``-prefixed. Returns the raw ``0x``-prefixed 65-byte signature
        (r32|s32|v1) exactly as Privy returns it (``v`` is not reinterpreted).
        """
        h = (hash_hex or "").strip().lower()
        if not h.startswith("0x"):
            h = "0x" + h
        body = {"method": "secp256k1_sign", "params": {"hash": h}}
        data = self._request("POST", f"/v1/wallets/{wallet_id}/rpc", body)
        return data["data"]["signature"]


def client_from_env() -> PrivyClientPort:
    """Return a live client if PRIVY_* secrets are present + valid, else fail-closed."""
    config = load_privy_config()
    if config is None:
        return UnavailablePrivyClient()
    try:
        return PrivyHttpClient.from_config(config)
    except PrivyUnavailable:
        return UnavailablePrivyClient()
