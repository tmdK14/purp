"""Security-hardening regression tests (Phase 6 WS1).

This file accumulates tests for each hardening task as they land. Sections
are kept separate so later tasks (M-series items) can append without
disturbing earlier coverage.
"""
from __future__ import annotations

import inspect

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.api import routes_marketplace, routes_wallets
from app.config import settings
from app.database import get_session
from app.main import app
from app.models import StrategyAgent
from app.services import auth as auth_mod
from app.v1 import routes as routes_mod
from app.v1.admin_auth import require_machine_admin
from app.v1.models import User


# ---------------------------------------------------------------------------
# Task 2 (M3): constant-time admin-token comparison
# ---------------------------------------------------------------------------

ADMIN_TOKEN = "task2-admin-token-abc123"


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)

    with Session(engine) as session:
        owner = User(wallet_address="0x" + "a" * 40)
        session.add(owner)
        session.flush()
        private_agent = StrategyAgent(
            owner_address=owner.wallet_address,
            owner_wallet_address=owner.wallet_address,
            owner_user_id=owner.id,
            name="Private Agent",
            slug="task2-private-agent",
            visibility="private",
        )
        session.add(private_agent)
        session.commit()
        session.refresh(owner)
        session.refresh(private_agent)
        seeded = {"owner_id": owner.id, "private_agent_id": private_agent.id}

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.seeded = seeded
    yield value
    app.dependency_overrides.clear()


# A stable authenticated admin route used purely as a protected-route fixture
# (the former paper-grants admin endpoint was removed with the paper-balance
# investor runtime). ``/v1/admin/vaults/{id}/fees/settle`` is gated by the same
# ``require_admin_principal`` + idempotency guard and 404s on a missing vault.
_ADMIN_ROUTE = "/v1/admin/vaults/999999/fees/settle"


def _grant_body() -> dict:
    return {
        "period_key": "fee:task2",
        "period_start": "2026-07-01T00:00:00+00:00",
        "period_end": "2026-07-31T00:00:00+00:00",
    }


def test_admin_token_compared_constant_time():
    """Phase 6 WS2 Task 3 retired the ambiguous admin-token branch from
    `require_principal` entirely -- it no longer touches `settings.admin_token`
    in any comparison, constant-time or otherwise. The constant-time
    machine-admin comparison now lives solely in
    `app.v1.admin_auth.require_machine_admin`."""
    src = inspect.getsource(auth_mod.require_principal)
    assert "admin_token" not in src, "require_principal must never mint an admin principal"
    assert "x_admin_token" not in src, "require_principal must never accept X-Admin-Token"

    machine_src = inspect.getsource(require_machine_admin)
    assert "compare_digest" in machine_src, "admin token must use hmac.compare_digest"
    assert "== settings.admin_token" not in machine_src, "must not use == for admin token"


def test_optional_principal_admin_token_compared_constant_time():
    """Phase 6 WS2 review fix: the admin-token branch was removed entirely
    from `_optional_principal` (it now resolves only wallet sessions). The
    non-raising machine-admin lookup used by the optional-visibility GET
    endpoints lives in `_optional_machine_admin` and must use the identical
    constant-time pattern."""
    principal_src = inspect.getsource(routes_mod._optional_principal)
    assert "is_admin=True" not in principal_src, "_optional_principal must never mint an admin principal"
    assert "admin_token" not in principal_src, "_optional_principal must never touch the admin token"

    src = inspect.getsource(routes_mod._optional_machine_admin)
    assert "compare_digest" in src, "admin token must use hmac.compare_digest"
    assert "== settings.admin_token" not in src, "must not use == for admin token"


def test_admin_token_behavior_preserved(client):
    """A protected admin route (Phase 6 WS2 Task 3: gated by
    `require_admin_principal`, not the retired `require_principal` admin
    branch): correct token authorizes, wrong token is rejected with the
    generic non-revealing admin-auth failure."""
    correct = client.post(
        _ADMIN_ROUTE,
        json=_grant_body(),
        headers={
            "X-Admin-Token": ADMIN_TOKEN,
            "Idempotency-Key": "task2-admin-grant-key-1",
        },
    )
    # Reaches the handler past the admin gate; fails later only because the
    # target vault does not exist.
    assert correct.status_code == 404, correct.text
    assert correct.json()["detail"] == "vault not found"

    # A wrong token never reaches the handler at all -- require_admin_principal
    # itself rejects it, with the same body as every other admin-auth failure.
    wrong = client.post(
        _ADMIN_ROUTE,
        json=_grant_body(),
        headers={
            "X-Admin-Token": "not-the-admin-token",
            "Idempotency-Key": "task2-admin-grant-key-2",
        },
    )
    assert wrong.status_code == 401
    assert wrong.json()["detail"] == "admin authentication failed"


def test_admin_token_never_authorizes_when_unset(client, monkeypatch):
    """When settings.admin_token is empty, no header value (including an
    empty one) may grant admin access.

    A non-empty `X-Admin-Token` attempt (correct or wrong value alike) routes
    into `require_machine_admin`, which fails closed with 503 (endpoint
    disabled) -- the same fail-closed default as the pre-existing
    `main.require_admin` gate it now backs. An empty header is treated as no
    attempt at all (falsy), so it falls through to the generic 401 admin-auth
    denial instead."""
    monkeypatch.setattr(settings, "admin_token", "")

    for header_value in (ADMIN_TOKEN, "not-the-admin-token"):
        response = client.post(
            _ADMIN_ROUTE,
            json=_grant_body(),
            headers={
                "X-Admin-Token": header_value,
                "Idempotency-Key": f"task2-admin-grant-empty-{header_value!r}",
            },
        )
        assert response.status_code == 503, response.text
        assert response.json()["detail"] == "admin endpoint disabled (no token configured)"

    empty = client.post(
        _ADMIN_ROUTE,
        json=_grant_body(),
        headers={"X-Admin-Token": "", "Idempotency-Key": "task2-admin-grant-empty"},
    )
    assert empty.status_code == 401, empty.text
    assert empty.json()["detail"] == "admin authentication failed"


def test_optional_principal_admin_token_behavior_preserved(client):
    """_optional_principal site: correct admin token can read a private
    agent; a wrong (or missing) token cannot see it exists."""
    agent_id = client.seeded["private_agent_id"]

    correct = client.get(
        f"/v1/agents/{agent_id}", headers={"X-Admin-Token": ADMIN_TOKEN}
    )
    assert correct.status_code == 200, correct.text
    assert correct.json()["id"] == agent_id

    wrong = client.get(
        f"/v1/agents/{agent_id}", headers={"X-Admin-Token": "not-the-admin-token"}
    )
    assert wrong.status_code == 404

    missing = client.get(f"/v1/agents/{agent_id}")
    assert missing.status_code == 404


def test_optional_principal_admin_token_never_authorizes_when_unset(
    client, monkeypatch
):
    monkeypatch.setattr(settings, "admin_token", "")
    agent_id = client.seeded["private_agent_id"]

    for header_value in (ADMIN_TOKEN, "", "not-the-admin-token"):
        response = client.get(
            f"/v1/agents/{agent_id}", headers={"X-Admin-Token": header_value}
        )
        assert response.status_code == 404, response.text


# ---------------------------------------------------------------------------
# Task 2 (M3) fix wave: four additional constant-time admin-token sites
# ---------------------------------------------------------------------------

FIX_WAVE_ADMIN_TOKEN = "task2-fixwave-admin-token-xyz789"

_FIX_WAVE_HELPERS = {
    "routes_wallets.require_wallet_admin": routes_wallets.require_wallet_admin,
    # routes_marketplace.require_marketplace_admin was removed with the simulated
    # marketplace product (live-testnet read model has no admin-mutating routes).
    # Phase 6 WS2 Task 3: `main.require_admin` is now a thin `Depends()`
    # passthrough to the explicit machine-admin dependency; the constant-time
    # comparison itself lives in `require_machine_admin`.
    "admin_auth.require_machine_admin": require_machine_admin,
}


@pytest.mark.parametrize("name,fn", list(_FIX_WAVE_HELPERS.items()))
def test_fix_wave_admin_helper_compared_constant_time(name, fn):
    """Each of the four sibling admin-token gates must use
    hmac.compare_digest instead of `!=`, mirroring the require_principal fix."""
    src = inspect.getsource(fn)
    assert "compare_digest" in src, f"{name}: admin token must use hmac.compare_digest"
    assert "!= settings.admin_token" not in src, f"{name}: must not use != for admin token"


def test_fix_wave_wallet_admin_behavior_preserved(monkeypatch):
    """require_wallet_admin: unset token -> 503; correct token -> passes;
    wrong token -> 403; missing/empty header -> 403 (no TypeError)."""
    monkeypatch.setattr(settings, "admin_token", "")
    with pytest.raises(HTTPException) as exc:
        routes_wallets.require_wallet_admin(x_admin_token=FIX_WAVE_ADMIN_TOKEN)
    assert exc.value.status_code == 503

    monkeypatch.setattr(settings, "admin_token", FIX_WAVE_ADMIN_TOKEN)

    # Correct token passes (returns None, raises nothing).
    assert routes_wallets.require_wallet_admin(x_admin_token=FIX_WAVE_ADMIN_TOKEN) is None

    with pytest.raises(HTTPException) as exc:
        routes_wallets.require_wallet_admin(x_admin_token="not-the-admin-token")
    assert exc.value.status_code == 403
    assert exc.value.detail == "invalid admin token"

    with pytest.raises(HTTPException) as exc:
        routes_wallets.require_wallet_admin(x_admin_token=None)
    assert exc.value.status_code == 403
    assert exc.value.detail == "invalid admin token"

    with pytest.raises(HTTPException) as exc:
        routes_wallets.require_wallet_admin(x_admin_token="")
    assert exc.value.status_code == 403
    assert exc.value.detail == "invalid admin token"


# ---------------------------------------------------------------------------
# Task 3 (M2): global request body-size cap
# ---------------------------------------------------------------------------


def test_oversized_body_rejected_globally(client):
    """A POST body over settings.max_request_bytes must be rejected with 413
    on a non-runtime path (the runtime guard only covers /v1/runtime/*)."""
    big = b"x" * (settings.max_request_bytes + 1)
    resp = client.post(
        "/auth/nonce", data=big, headers={"content-type": "application/json"}
    )
    assert resp.status_code == 413, resp.text
    body = resp.json()
    assert body["code"] == "PAYLOAD_TOO_LARGE"
    assert body["details"] == {"maximum_bytes": settings.max_request_bytes}


def test_normal_body_accepted_globally(client):
    """A normal small JSON body must pass the size guard (may still fail
    later validation/business logic; it just must not be 413)."""
    resp = client.post("/auth/nonce", json={"address": "0x" + "a" * 40})
    assert resp.status_code != 413, resp.text


# ---------------------------------------------------------------------------
# Task 4 (audit item 23): security-response headers on every response
# ---------------------------------------------------------------------------


def test_security_headers_on_success(client):
    """A normal 200 response carries the full fixed header set with the
    exact values the audit requires. /health needs no auth and always 200s."""
    r = client.get("/health")
    assert r.status_code == 200, r.text
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["permissions-policy"] == (
        "geolocation=(), microphone=(), camera=()"
    )
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


def test_security_headers_on_error(client):
    """The same headers must appear on error responses, not just 200s --
    a nonexistent agent id (int-typed path param) is a clean 404."""
    r = client.get("/v1/agents/999999999")
    assert r.status_code == 404, r.text
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["permissions-policy"] == (
        "geolocation=(), microphone=(), camera=()"
    )
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


def test_hsts_absent_by_default(client):
    """Local dev and any deployment that hasn't opted in must never assert
    HSTS -- it is only true once TLS termination is guaranteed."""
    r = client.get("/health")
    assert "strict-transport-security" not in r.headers


def test_hsts_present_when_enabled(client, monkeypatch):
    monkeypatch.setattr(settings, "security_hsts_enabled", True)
    r = client.get("/health")
    assert r.headers["strict-transport-security"] == (
        "max-age=63072000; includeSubDomains"
    )


def test_security_headers_present_on_docs(client):
    """The other four headers still apply to the Swagger UI page..."""
    r = client.get("/docs")
    assert r.status_code == 200, r.text
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"


def test_csp_exempted_on_docs(client):
    """...but the restrictive API CSP is NOT applied to /docs, /redoc, or
    /openapi.json: `default-src 'none'` would block the CDN-hosted Swagger UI
    JS/CSS and its XHR fetch of the schema, breaking the docs page entirely."""
    for path in ("/docs", "/redoc", "/openapi.json"):
        r = client.get(path)
        assert r.status_code == 200, (path, r.text)
        assert "content-security-policy" not in r.headers, path


def test_security_headers_on_truly_unhandled_exception(client):
    """`handle_unexpected_error` (main.py:388-411) is registered on the bare
    `Exception` class, which makes it Starlette's `ServerErrorMiddleware`
    handler -- a path *outside* every `@app.middleware("http")` layer,
    including `security_response_headers`. A handled V1Error/HTTPException
    never exercises this code path, so this test forces a genuinely
    unhandled exception through the real route stack and confirms the
    handler stamps the same five headers itself rather than relying on the
    middleware."""

    @app.get("/__test_truly_unhandled_error__")
    def _boom():  # pragma: no cover - body never completes normally
        raise RuntimeError("intentional unhandled exception for test coverage")

    try:
        raw_client = TestClient(app, raise_server_exceptions=False)
        r = raw_client.get("/__test_truly_unhandled_error__")
        assert r.status_code == 500, r.text
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["permissions-policy"] == (
            "geolocation=(), microphone=(), camera=()"
        )
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["content-security-policy"] == (
            "default-src 'none'; frame-ancestors 'none'"
        )
    finally:
        app.router.routes = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) != "/__test_truly_unhandled_error__"
        ]


# --- CORS: explicit audited allow_headers (real OPTIONS preflight) -------------

_ALLOWED_ORIGIN = "http://localhost:3000"  # present in the default cors_origin_list
_DISALLOWED_ORIGIN = "http://evil.example.com"
_AUDITED_HEADERS = ["authorization", "content-type", "idempotency-key", "privy-id-token"]


def _preflight(client: TestClient, origin: str, request_headers: str):
    return client.options(
        "/auth/privy/exchange",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": request_headers,
        },
    )


@pytest.fixture()
def cors_client():
    return TestClient(app)


@pytest.mark.parametrize("header", _AUDITED_HEADERS)
def test_preflight_allows_each_audited_header(cors_client, header):
    r = _preflight(cors_client, _ALLOWED_ORIGIN, header)
    assert r.status_code in (200, 204)
    assert r.headers.get("access-control-allow-origin") == _ALLOWED_ORIGIN
    allow = r.headers.get("access-control-allow-headers", "").lower()
    assert header in allow
    assert "*" not in allow  # no wildcard header allow-list
    # credentials are NOT enabled
    assert r.headers.get("access-control-allow-credentials") != "true"


def test_preflight_allows_all_four_headers_together(cors_client):
    r = _preflight(cors_client, _ALLOWED_ORIGIN, ", ".join(_AUDITED_HEADERS))
    assert r.status_code in (200, 204)
    assert r.headers.get("access-control-allow-origin") == _ALLOWED_ORIGIN
    allow = r.headers.get("access-control-allow-headers", "").lower()
    for h in _AUDITED_HEADERS:
        assert h in allow
    assert "*" not in allow
    assert r.headers.get("access-control-allow-credentials") != "true"


def test_preflight_header_matching_is_case_insensitive(cors_client):
    # request with mixed / upper case must still be accepted
    r = _preflight(cors_client, _ALLOWED_ORIGIN, "Authorization, PRIVY-ID-TOKEN, Idempotency-Key")
    assert r.status_code in (200, 204)
    assert r.headers.get("access-control-allow-origin") == _ALLOWED_ORIGIN
    allow = r.headers.get("access-control-allow-headers", "").lower()
    assert {"authorization", "privy-id-token", "idempotency-key"} <= set(
        h.strip() for h in allow.split(",")
    )


def test_preflight_disallowed_origin_not_granted(cors_client):
    r = _preflight(cors_client, _DISALLOWED_ORIGIN, "authorization")
    # a disallowed origin must never be echoed back as allowed
    assert r.headers.get("access-control-allow-origin") != _DISALLOWED_ORIGIN


def test_cors_config_unchanged_origins_credentials_methods():
    # the audited header change must not have touched origins/regex/credentials/methods
    mw = [m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware"][0]
    kwargs = mw.kwargs
    assert kwargs["allow_credentials"] is False
    assert kwargs["allow_methods"] == ["*"]
    assert kwargs["allow_origins"] == settings.cors_origin_list
    assert kwargs["allow_origin_regex"] == settings.cors_origin_regex
    allowed = {h.lower() for h in kwargs["allow_headers"]}
    assert allowed == set(_AUDITED_HEADERS)  # exactly the audited inventory, no wildcard
    assert "*" not in allowed
