"""Thin HTTP client for the WS2 admin-auth and admin-controls endpoints.

The transport is injectable (``transport=``) so tests never need a live
server -- see ``apps/api/app/tests/test_purp_admin_cli.py``. The default
transport uses ``httpx`` (already a backend dependency).

Every state-changing control call sends ``Idempotency-Key`` (auto-generated
via :func:`generate_idempotency_key` unless the caller overrides it) and a
JSON body carrying ``reason``/``confirm``/``expected_state`` -- the exact
shape ``AdminControlRequest`` (``app/v1/admin_controls.py``) expects.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Callable, Protocol


def generate_idempotency_key() -> str:
    """A fresh, random idempotency key -- auto-generated for every
    state-changing command unless the caller passes ``--idempotency-key``.
    """
    return f"purp-admin_{uuid.uuid4().hex}"


@dataclass(frozen=True)
class ClientResponse:
    status_code: int
    body: dict[str, Any]


class Transport(Protocol):
    def __call__(
        self,
        *,
        method: str,
        path: str,
        json_body: dict[str, Any] | None,
        headers: dict[str, str],
    ) -> ClientResponse: ...


class AdminApiError(RuntimeError):
    def __init__(self, response: ClientResponse) -> None:
        self.response = response
        super().__init__(f"admin API error: HTTP {response.status_code}")


class AdminClient:
    """Talks to ``/auth/admin/*`` and ``/v1/admin/*``.

    ``token`` is the human-admin bearer token (kept only in memory here --
    persistence, if any, is entirely the caller's responsibility via
    ``credentials.py``). ``machine_token``, if set, is sent as
    ``X-Admin-Token`` instead and is READ from the environment by the
    caller -- this client never writes it anywhere.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        machine_token: str | None = None,
        transport: Transport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._machine_token = machine_token
        self._transport = transport or self._default_transport

    # -- transport -----------------------------------------------------

    def _default_transport(
        self,
        *,
        method: str,
        path: str,
        json_body: dict[str, Any] | None,
        headers: dict[str, str],
    ) -> ClientResponse:
        import httpx

        with httpx.Client(base_url=self.base_url, timeout=30.0) as http_client:
            response = http_client.request(method, path, json=json_body, headers=headers)
        return ClientResponse(status_code=response.status_code, body=_safe_json(response))

    def _auth_headers(self) -> dict[str, str]:
        if self._machine_token:
            return {"X-Admin-Token": self._machine_token}
        if self._token:
            return {"Authorization": f"Bearer {self._token}"}
        return {}

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> ClientResponse:
        headers = {**self._auth_headers(), **(extra_headers or {})}
        response = self._transport(method=method, path=path, json_body=json_body, headers=headers)
        if response.status_code >= 400:
            raise AdminApiError(response)
        return response

    # -- login state machine (Task 4) -----------------------------------

    def create_login_request(self, *, redirect_uri: str, state_hash: str, pkce_challenge: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/admin/login-requests",
            json_body={
                "redirect_uri": redirect_uri,
                "state_hash": state_hash,
                "pkce_challenge": pkce_challenge,
                "pkce_method": "S256",
            },
        ).body

    def exchange(self, *, request_id: str, code: str, code_verifier: str, state: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/auth/admin/exchange",
            json_body={
                "request_id": request_id,
                "code": code,
                "code_verifier": code_verifier,
                "state": state,
            },
        ).body

    def logout(self) -> None:
        self._request("POST", "/auth/admin/logout")

    def logout_all(self) -> None:
        self._request("POST", "/auth/admin/logout-all")

    # -- admin controls ---------------------------------------------------

    def post_control(
        self,
        path: str,
        *,
        reason: str,
        confirm: bool,
        expected_state: str | None = None,
        idempotency_key: str | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        key = idempotency_key or generate_idempotency_key()
        body = {"reason": reason, "confirm": confirm, "expected_state": expected_state}
        if extra_body:
            body.update(extra_body)
        return self._request(
            "POST",
            path,
            json_body=body,
            extra_headers={"Idempotency-Key": key},
        ).body


def _safe_json(response: Any) -> dict[str, Any]:
    try:
        data = response.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {"value": data}
