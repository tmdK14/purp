"""Forbidden-admin-access matrix for WS2 (Task 16, WS2 closeout).

Extends WS1's forbidden-capability regression
(``test_v1_forbidden_capabilities.py``) to the admin surface added by WS2: for
EVERY admin-authenticated endpoint, a runtime agent credential and a wallet
``UserSession`` bearer must both be denied (401/403).

The endpoint set is discovered by walking the app's own route table via
``app.openapi()`` (which FastAPI derives directly from ``app.routes`` at call
time) -- never a hardcoded list -- so a newly added admin endpoint is swept
automatically and this test cannot silently go stale. Only the admin-*login*
bootstrap endpoints (``/auth/admin/login-requests``,
``/auth/admin/login-requests/{request_id}/approve``, ``/auth/admin/exchange``)
are excluded, via an explicit, documented allowlist: they are the
unauthenticated (or wallet-authenticated, for ``approve``) bootstrap steps of
the admin login state machine itself, not admin-authenticated controls --
``approve`` in particular is *supposed* to accept an ordinary wallet session,
so asserting it denies one would be asserting the opposite of its designed
behavior. ``/auth/admin/logout`` and ``/auth/admin/logout-all`` require a real
human AdminSession (``require_human_admin``) and are therefore INCLUDED in the
sweep.

This file is test-only; no production code is expected to change. If any
admin endpoint here fails to deny a runtime or wallet credential, that is a
CRITICAL security finding, not a test to relax.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import UserSession
from app.services.auth import _hash
from app.v1.credentials import CANONICAL_RUNTIME_SCOPES, generate_agent_key
from app.v1.models import AgentApiKey

# ---------------------------------------------------------------------------
# Route-table walk: derive the admin endpoint set from the app itself.
# ---------------------------------------------------------------------------

_ADMIN_PATH_PREFIXES = ("/v1/admin", "/auth/admin")
_HTTP_METHODS = {"get", "post", "put", "patch", "delete"}

# Documented exclusion: the unauthenticated (or wallet-authenticated, for
# `approve`) bootstrap steps of the admin *login* state machine -- not
# admin-authenticated controls. See module docstring for the full rationale
# per endpoint.
ADMIN_LOGIN_BOOTSTRAP_ALLOWLIST: set[tuple[str, str]] = {
    ("POST", "/auth/admin/login-requests"),
    ("POST", "/auth/admin/login-requests/{request_id}/approve"),
    ("POST", "/auth/admin/exchange"),
}


def _walk_admin_endpoints() -> list[tuple[str, str]]:
    """Walk the live app's route table (via ``app.openapi()``, which FastAPI
    derives from ``app.routes``/the router at call time) and return every
    ``(METHOD, path_template)`` pair whose path starts with an admin prefix.

    Deliberately does not hardcode a static endpoint list: as new admin
    endpoints are added to the app, they appear here automatically the next
    time this test runs.
    """
    spec = app.openapi()
    endpoints: list[tuple[str, str]] = []
    for path, operations in spec["paths"].items():
        if not path.startswith(_ADMIN_PATH_PREFIXES):
            continue
        for method in operations:
            if method.lower() in _HTTP_METHODS:
                endpoints.append((method.upper(), path))
    return sorted(endpoints)


ALL_ADMIN_ENDPOINTS = _walk_admin_endpoints()
SWEPT_ADMIN_ENDPOINTS = [
    endpoint for endpoint in ALL_ADMIN_ENDPOINTS if endpoint not in ADMIN_LOGIN_BOOTSTRAP_ALLOWLIST
]


# ---------------------------------------------------------------------------
# Path-parameter and body filling -- enough to reach each endpoint's auth
# dependency; auth denies before body/DB validation (verified empirically:
# every admin endpoint here returns 401 for an unauthenticated request with
# an empty body, before any 422). Real ids are unnecessary: a denial happens
# before any row lookup.
# ---------------------------------------------------------------------------

_PATH_PARAM_FILL = {
    "agent_id": "1",
    "vault_id": "1",
    "key_id": "1",
    "market_id": "1",
    "accrual_id": "1",
    "request_id": "admlrq_sweep-dummy",
}

_GENERIC_ADMIN_CONTROL_BODY = {"reason": "forbidden-admin-sweep test reason", "confirm": True}

# Per-path body overrides for the handful of endpoints whose request body is
# not the generic `AdminControlRequest` shape (the pre-existing WS1
# `admin_router` endpoints, and the `reconciliation/run` discriminated union).
_BODY_OVERRIDES: dict[str, dict | None] = {
    "/v1/admin/paper-grants": {"user_id": 1, "amount": "1.00"},
    "/v1/admin/vaults/{vault_id}/fees/settle": {
        "period_key": "forbidden-sweep-period",
        "period_start": "2024-01-01T00:00:00Z",
        "period_end": "2024-01-02T00:00:00Z",
    },
    "/v1/admin/fee-accruals/{accrual_id}/reverse": {"reason": "forbidden-admin-sweep reversal"},
    "/v1/admin/jobs/vault-accounting/run": None,
    "/v1/admin/feature-flags": {
        "flag": "paper_trading_enabled",
        "subject_type": "global",
        "subject_id": "global",
        "enabled": True,
    },
    "/v1/admin/reconciliation/run": {**_GENERIC_ADMIN_CONTROL_BODY, "scope": "global"},
    "/auth/admin/logout": None,
    "/auth/admin/logout-all": None,
}


def _fill_path(path_template: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: _PATH_PARAM_FILL.get(m.group(1), "1"), path_template)


def _body_for(method: str, path_template: str) -> dict | None:
    if method == "GET":
        return None
    if path_template in _BODY_OVERRIDES:
        return _BODY_OVERRIDES[path_template]
    return dict(_GENERIC_ADMIN_CONTROL_BODY)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "ws2-task16-forbidden-admin-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 3)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_token", "ws2-task16-machine-admin-token")

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def _mint_runtime_credential(engine) -> str:
    """Mint one legitimately, fully-canonically-scoped runtime agent credential.

    No owning agent/deployment row is seeded -- every sweep denial here
    happens at the auth dependency, before any row is ever loaded, so an
    orphaned (agent_id=None-like) credential exercises the exact same auth
    path as a fully-seeded one.
    """
    generated = generate_agent_key("paper", settings.pepper_registry)
    with Session(engine) as session:
        credential = AgentApiKey(
            agent_id=1,
            deployment_id=1,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=sorted(CANONICAL_RUNTIME_SCOPES),
            environment="paper",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
    return generated.plaintext


def _mint_wallet_bearer(engine, *, address: str = "0x" + "c" * 40) -> str:
    raw = "wallet-" + secrets.token_urlsafe(24)
    with Session(engine) as session:
        session.add(
            UserSession(
                address=address,
                token_hash=_hash(raw),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        session.commit()
    return raw


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_admin_endpoint_enumeration_is_non_empty():
    """The walked set of admin endpoints must be non-empty (guards against a
    vacuous sweep that would trivially "pass" by testing nothing), and must
    include every one of the 14 WS2 admin controls (agent pause/resume, vault
    deposits close/open, close-only set/clear, key revoke/revoke-all, market
    disable/enable, the three emergency-flag pairs, performance-under-review
    mark/clear, NAV recalculate, and reconciliation run)."""
    assert len(ALL_ADMIN_ENDPOINTS) > 0
    assert len(SWEPT_ADMIN_ENDPOINTS) >= 14

    required_control_endpoints = {
        ("POST", "/v1/admin/agents/{agent_id}/pause"),
        ("POST", "/v1/admin/agents/{agent_id}/resume"),
        ("POST", "/v1/admin/vaults/{vault_id}/deposits/close"),
        ("POST", "/v1/admin/vaults/{vault_id}/deposits/open"),
        ("POST", "/v1/admin/vaults/{vault_id}/close-only/set"),
        ("POST", "/v1/admin/vaults/{vault_id}/close-only/clear"),
        ("POST", "/v1/admin/agents/{agent_id}/keys/{key_id}/revoke"),
        ("POST", "/v1/admin/agents/{agent_id}/keys/revoke-all"),
        ("POST", "/v1/admin/markets/{market_id}/disable"),
        ("POST", "/v1/admin/markets/{market_id}/enable"),
        ("POST", "/v1/admin/flags/paper-trading/disable"),
        ("POST", "/v1/admin/flags/paper-trading/enable"),
        ("POST", "/v1/admin/flags/paper-deposits/disable"),
        ("POST", "/v1/admin/flags/paper-deposits/enable"),
        ("POST", "/v1/admin/flags/paper-withdrawals/disable"),
        ("POST", "/v1/admin/flags/paper-withdrawals/enable"),
        ("POST", "/v1/admin/agents/{agent_id}/performance/under-review/mark"),
        ("POST", "/v1/admin/agents/{agent_id}/performance/under-review/clear"),
        ("POST", "/v1/admin/vaults/{vault_id}/nav/recalculate"),
        ("POST", "/v1/admin/reconciliation/run"),
    }
    missing = required_control_endpoints - set(ALL_ADMIN_ENDPOINTS)
    assert not missing, f"walked route table is missing expected admin controls: {missing}"

    # And the pre-WS2 admin_router endpoints (paper-grants, fee
    # settle/reverse, vault-accounting job, invariants, generic feature-flag
    # override) are still swept too.
    required_legacy_endpoints = {
        ("POST", "/v1/admin/paper-grants"),
        ("POST", "/v1/admin/vaults/{vault_id}/fees/settle"),
        ("POST", "/v1/admin/fee-accruals/{accrual_id}/reverse"),
        ("POST", "/v1/admin/jobs/vault-accounting/run"),
        ("GET", "/v1/admin/accounting/invariants"),
        ("PUT", "/v1/admin/feature-flags"),
    }
    missing_legacy = required_legacy_endpoints - set(ALL_ADMIN_ENDPOINTS)
    assert not missing_legacy, f"walked route table is missing legacy admin endpoints: {missing_legacy}"

    # The admin-login state machine's non-bootstrap endpoints (logout,
    # logout-all) must be swept; the bootstrap ones must be excluded, but
    # only via the documented allowlist above -- never silently dropped.
    assert ("POST", "/auth/admin/logout") in SWEPT_ADMIN_ENDPOINTS
    assert ("POST", "/auth/admin/logout-all") in SWEPT_ADMIN_ENDPOINTS
    for endpoint in ADMIN_LOGIN_BOOTSTRAP_ALLOWLIST:
        assert endpoint in ALL_ADMIN_ENDPOINTS  # allowlist entries are real, not stale
        assert endpoint not in SWEPT_ADMIN_ENDPOINTS


@pytest.mark.parametrize("method,path_template", SWEPT_ADMIN_ENDPOINTS)
def test_every_admin_endpoint_denies_runtime_credential(client, method, path_template):
    """A valid, fully-canonically-scoped runtime agent credential must be
    denied (401/403) at every swept admin endpoint. A 2xx, or a validation
    error that implies the request got PAST the admin-auth dependency (e.g. a
    422 on a field the endpoint would only ever validate after authorizing),
    is a CRITICAL finding: it would mean a runtime credential can reach an
    admin control.
    """
    credential = _mint_runtime_credential(client.engine)
    url = _fill_path(path_template)
    body = _body_for(method, path_template)
    kwargs: dict = {"headers": {"Authorization": f"Bearer {credential}"}}
    if body is not None:
        kwargs["json"] = body
    resp = client.request(method, url, **kwargs)
    assert resp.status_code in (401, 403), (
        f"CRITICAL: runtime credential was NOT denied at {method} {path_template} "
        f"-- got {resp.status_code}: {resp.text}"
    )


@pytest.mark.parametrize("method,path_template", SWEPT_ADMIN_ENDPOINTS)
def test_every_admin_endpoint_denies_wallet_session(client, method, path_template):
    """A wallet ``UserSession`` bearer (an ordinary logged-in investor/owner,
    never an admin) must be denied (401/403) at every swept admin endpoint.
    A 2xx, or a validation error implying the request got PAST admin-auth, is
    a CRITICAL finding: it would mean any logged-in wallet can reach an
    admin control.
    """
    wallet_token = _mint_wallet_bearer(client.engine)
    url = _fill_path(path_template)
    body = _body_for(method, path_template)
    kwargs: dict = {"headers": {"Authorization": f"Bearer {wallet_token}"}}
    if body is not None:
        kwargs["json"] = body
    resp = client.request(method, url, **kwargs)
    assert resp.status_code in (401, 403), (
        f"CRITICAL: wallet session was NOT denied at {method} {path_template} "
        f"-- got {resp.status_code}: {resp.text}"
    )
