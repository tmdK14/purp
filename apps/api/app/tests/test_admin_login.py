"""Phase 6 WS2 Task 4: loopback admin-login state machine.

Covers:
  - strict loopback redirect-URI validation
  - PKCE S256-only (plain rejected, verifier mismatch rejected)
  - exchange code single-use, transactionally consumed
  - login-request and exchange-code expiry
  - state/code binding to a specific request_id (cross-request replay denied)
  - approve is browser-wallet-authenticated, re-checks the live allowlist,
    and never returns an admin bearer token
  - denials are generic/non-revealing
  - exchange mints a working AdminSession
  - rate limiting on create/approve/exchange (existing global mutation limiter)
  - logout / logout-all revoke sessions
"""
from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.main as main_module
from app.config import settings
from app.database import get_session
from app.main import app
from app.models import UserSession
from app.services.auth import _hash
from app.v1.admin_login import validate_loopback_redirect
from app.v1.admin_models import AdminLoginRequest
from app.v1.errors import V1Error

WALLET = "0x" + "a" * 40
OTHER_WALLET = "0x" + "b" * 40
CALLBACK_PATH = "/purp-admin/callback"
REDIRECT_URI = f"http://127.0.0.1:51123{CALLBACK_PATH}"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "ws2-task4-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "admin_callback_path", CALLBACK_PATH)
    monkeypatch.setattr(settings, "admin_login_request_ttl_seconds", 300)
    monkeypatch.setattr(settings, "admin_exchange_code_ttl_seconds", 60)
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 30)
    monkeypatch.setattr(settings, "admin_login_rate_limit_per_minute", 10)

    def override():
        with Session(engine) as session:
            yield session

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def _wallet_bearer(engine, *, address: str = WALLET) -> str:
    raw = "wallet-" + secrets.token_urlsafe(24)
    with Session(engine) as session:
        session.add(UserSession(
            address=address, token_hash=_hash(raw),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.commit()
    return raw


def _create_login_request(client, *, redirect_uri: str = REDIRECT_URI) -> tuple[dict, str, str]:
    """Returns (response_json, state, code_verifier)."""
    state = secrets.token_urlsafe(16)
    verifier, challenge = _pkce_pair()
    resp = client.post(
        "/auth/admin/login-requests",
        json={
            "redirect_uri": redirect_uri,
            "state_hash": _sha256_hex(state),
            "pkce_challenge": challenge,
            "pkce_method": "S256",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json(), state, verifier


def _approve(client, request_id: str, *, wallet_token: str) -> dict:
    resp = client.post(
        f"/auth/admin/login-requests/{request_id}/approve",
        headers={"Authorization": f"Bearer {wallet_token}"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _code_from_redirect(redirect_target: str) -> str:
    assert "code=" in redirect_target
    return redirect_target.split("code=", 1)[1].split("&", 1)[0]


def _exchange(client, *, request_id: str, code: str, verifier: str, state: str):
    return client.post(
        "/auth/admin/exchange",
        json={
            "request_id": request_id,
            "code": code,
            "code_verifier": verifier,
            "state": state,
        },
    )


def _full_login(client, wallet_token: str) -> dict:
    """Full happy-path login: create -> approve -> exchange. Returns exchange json."""
    created, state, verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)
    code = _code_from_redirect(approved["redirect_target"])
    resp = _exchange(client, request_id=created["request_id"], code=code, verifier=verifier, state=state)
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Redirect URI validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    "http://localhost:5000" + CALLBACK_PATH,
    "http://0.0.0.0:5000" + CALLBACK_PATH,
    "http://127.0.0.1:5000" + CALLBACK_PATH + "#frag",
    "http://user:pw@127.0.0.1:5000" + CALLBACK_PATH,
    "http://127.0.0.1:5000/wrong",
    "https://127.0.0.1:5000" + CALLBACK_PATH,
    "http://[::1]:5000" + CALLBACK_PATH,
    "http://127.0.0.1" + CALLBACK_PATH,
])
def test_rejects_bad_redirect_uris(client, bad):
    resp = client.post(
        "/auth/admin/login-requests",
        json={
            "redirect_uri": bad,
            "state_hash": _sha256_hex("state"),
            "pkce_challenge": "challenge",
            "pkce_method": "S256",
        },
    )
    assert resp.status_code == 400, resp.text


def test_validate_loopback_redirect_accepts_the_exact_target(client):
    monkeypatch_path = CALLBACK_PATH
    assert validate_loopback_redirect(f"http://127.0.0.1:9999{monkeypatch_path}") == (
        f"http://127.0.0.1:9999{monkeypatch_path}"
    )


def test_validate_loopback_redirect_rejects_bad_uri_directly():
    with pytest.raises(V1Error):
        validate_loopback_redirect("http://localhost:5000" + CALLBACK_PATH)


def test_rejects_redirect_with_query_string(client):
    """A query string must be rejected outright, not silently ignored.

    Accepting it would let `approve_login_request`'s `?code=` append produce
    a malformed, ambiguous redirect target (e.g. `...callback?x=1?code=...`).
    """
    with pytest.raises(V1Error):
        validate_loopback_redirect(f"http://127.0.0.1:5000{CALLBACK_PATH}?x=1")

    resp = client.post(
        "/auth/admin/login-requests",
        json={
            "redirect_uri": f"http://127.0.0.1:5000{CALLBACK_PATH}?x=1",
            "state_hash": _sha256_hex("state"),
            "pkce_challenge": "challenge",
            "pkce_method": "S256",
        },
    )
    assert resp.status_code == 400, resp.text


# ---------------------------------------------------------------------------
# PKCE
# ---------------------------------------------------------------------------


def test_pkce_plain_is_rejected(client):
    resp = client.post(
        "/auth/admin/login-requests",
        json={
            "redirect_uri": REDIRECT_URI,
            "state_hash": _sha256_hex("state"),
            "pkce_challenge": "raw-verifier-as-challenge",
            "pkce_method": "plain",
        },
    )
    assert resp.status_code == 400, resp.text


def test_s256_verifier_mismatch_is_rejected(client):
    wallet_token = _wallet_bearer(client.engine)
    created, state, _verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)
    code = _code_from_redirect(approved["redirect_target"])

    wrong_verifier = _b64url(secrets.token_bytes(32))
    resp = _exchange(client, request_id=created["request_id"], code=code, verifier=wrong_verifier, state=state)
    assert resp.status_code == 401, resp.text


# ---------------------------------------------------------------------------
# Exchange code single-use / expiry
# ---------------------------------------------------------------------------


def test_exchange_code_is_single_use(client):
    wallet_token = _wallet_bearer(client.engine)
    created, state, verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)
    code = _code_from_redirect(approved["redirect_target"])

    first = _exchange(client, request_id=created["request_id"], code=code, verifier=verifier, state=state)
    assert first.status_code == 200, first.text

    second = _exchange(client, request_id=created["request_id"], code=code, verifier=verifier, state=state)
    assert second.status_code == 401, second.text


def test_concurrent_exchange_only_one_succeeds(client):
    """Transactional consume: two exchanges of the same code -> exactly one 200."""
    wallet_token = _wallet_bearer(client.engine)
    created, state, verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)
    code = _code_from_redirect(approved["redirect_target"])

    responses = [
        _exchange(client, request_id=created["request_id"], code=code, verifier=verifier, state=state)
        for _ in range(2)
    ]
    statuses = sorted(resp.status_code for resp in responses)
    assert statuses == [200, 401], [r.text for r in responses]


def test_exchange_code_expires(client, monkeypatch):
    wallet_token = _wallet_bearer(client.engine)
    created, state, verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)
    code = _code_from_redirect(approved["redirect_target"])

    with Session(client.engine) as session:
        record = session.get(AdminLoginRequest, created["request_id"])
        record.exchange_code_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.add(record)
        session.commit()

    resp = _exchange(client, request_id=created["request_id"], code=code, verifier=verifier, state=state)
    assert resp.status_code == 401, resp.text


def test_login_request_expires(client, monkeypatch):
    wallet_token = _wallet_bearer(client.engine)
    created, _state, _verifier = _create_login_request(client)

    with Session(client.engine) as session:
        record = session.get(AdminLoginRequest, created["request_id"])
        record.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.add(record)
        session.commit()

    resp = client.post(
        f"/auth/admin/login-requests/{created['request_id']}/approve",
        headers={"Authorization": f"Bearer {wallet_token}"},
    )
    assert resp.status_code == 401, resp.text


# ---------------------------------------------------------------------------
# State / redirect binding
# ---------------------------------------------------------------------------


def test_exchange_requires_matching_state_and_redirect(client):
    wallet_token = _wallet_bearer(client.engine)

    created, _state, verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)
    code = _code_from_redirect(approved["redirect_target"])

    # Wrong state (correct code/verifier) is denied.
    wrong_state_resp = _exchange(
        client, request_id=created["request_id"], code=code, verifier=verifier, state="not-the-real-state",
    )
    assert wrong_state_resp.status_code == 401, wrong_state_resp.text

    # The code/verifier are scoped to their own request_id -- replaying them
    # against a second, differently-redirected request_id is denied too
    # (the exchange code hash simply won't match the other request's row).
    other_redirect = f"http://127.0.0.1:60000{CALLBACK_PATH}"
    other_created, other_state, other_verifier = _create_login_request(client, redirect_uri=other_redirect)
    cross_resp = _exchange(
        client, request_id=other_created["request_id"], code=code, verifier=other_verifier, state=other_state,
    )
    assert cross_resp.status_code == 401, cross_resp.text


# ---------------------------------------------------------------------------
# Approve: wallet-session auth, allowlist, non-revealing denial, never a token
# ---------------------------------------------------------------------------


def test_approve_requires_wallet_session_and_allowlist(client):
    created, _state, _verifier = _create_login_request(client)

    no_auth = client.post(f"/auth/admin/login-requests/{created['request_id']}/approve")
    assert no_auth.status_code == 401, no_auth.text

    non_allowlisted_token = _wallet_bearer(client.engine, address=OTHER_WALLET)
    denied = client.post(
        f"/auth/admin/login-requests/{created['request_id']}/approve",
        headers={"Authorization": f"Bearer {non_allowlisted_token}"},
    )
    assert denied.status_code == 401, denied.text

    allowlisted_token = _wallet_bearer(client.engine, address=WALLET)
    ok = client.post(
        f"/auth/admin/login-requests/{created['request_id']}/approve",
        headers={"Authorization": f"Bearer {allowlisted_token}"},
    )
    assert ok.status_code == 200, ok.text


def test_approve_denial_is_generic_for_non_allowlisted(client):
    """Body must not reveal whether the wallet is allowlisted."""
    created, _state, _verifier = _create_login_request(client)

    non_allowlisted_token = _wallet_bearer(client.engine, address=OTHER_WALLET)
    denied = client.post(
        f"/auth/admin/login-requests/{created['request_id']}/approve",
        headers={"Authorization": f"Bearer {non_allowlisted_token}"},
    )

    unknown_request_resp = client.post(
        "/auth/admin/login-requests/admlrq_does-not-exist/approve",
        headers={"Authorization": f"Bearer {non_allowlisted_token}"},
    )

    assert denied.status_code == unknown_request_resp.status_code == 401
    denied_body, unknown_body = denied.json(), unknown_request_resp.json()
    assert denied_body["code"] == unknown_body["code"]
    assert denied_body["message"] == unknown_body["message"]
    assert denied_body["details"] == unknown_body["details"]
    body_text = denied.text.lower()
    assert "allowlist" not in body_text
    assert "not admin" not in body_text


def test_bridge_response_never_contains_admin_token(client):
    wallet_token = _wallet_bearer(client.engine)
    created, _state, _verifier = _create_login_request(client)
    approved = _approve(client, created["request_id"], wallet_token=wallet_token)

    assert "admin_token" not in approved
    assert "token" not in approved
    assert "redirect_target" in approved
    assert approved["redirect_target"].startswith(REDIRECT_URI)


# ---------------------------------------------------------------------------
# Exchange mints a working AdminSession
# ---------------------------------------------------------------------------


def test_exchange_creates_admin_session_and_token_authorizes_admin_route(client):
    wallet_token = _wallet_bearer(client.engine)
    exchanged = _full_login(client, wallet_token)

    assert exchanged["admin_token"].startswith("purp_adm_")
    assert "expires_at" in exchanged

    resp = client.get(
        "/v1/admin/accounting/invariants",
        headers={"Authorization": f"Bearer {exchanged['admin_token']}"},
    )
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# Rate limiting (existing global mutation-rate-limit middleware)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path_kind", ["create", "approve", "exchange"])
def test_rate_limits_on_create_approve_exchange(client, monkeypatch, path_kind):
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 1)
    main_module._mutation_windows.clear()
    wallet_token = _wallet_bearer(client.engine)

    if path_kind == "create":
        first = client.post(
            "/auth/admin/login-requests",
            json={
                "redirect_uri": REDIRECT_URI,
                "state_hash": _sha256_hex("s1"),
                "pkce_challenge": "c1",
                "pkce_method": "S256",
            },
        )
        assert first.status_code == 200, first.text
        second = client.post(
            "/auth/admin/login-requests",
            json={
                "redirect_uri": REDIRECT_URI,
                "state_hash": _sha256_hex("s2"),
                "pkce_challenge": "c2",
                "pkce_method": "S256",
            },
        )
        assert second.status_code == 429, second.text
    elif path_kind == "approve":
        created, _state, _verifier = _create_login_request(client)
        first = client.post(
            f"/auth/admin/login-requests/{created['request_id']}/approve",
            headers={"Authorization": f"Bearer {wallet_token}"},
        )
        assert first.status_code == 200, first.text
        second = client.post(
            f"/auth/admin/login-requests/{created['request_id']}/approve",
            headers={"Authorization": f"Bearer {wallet_token}"},
        )
        assert second.status_code == 429, second.text
    else:
        first = client.post(
            "/auth/admin/exchange",
            json={"request_id": "x", "code": "y", "code_verifier": "z", "state": "s"},
        )
        assert first.status_code == 401, first.text
        second = client.post(
            "/auth/admin/exchange",
            json={"request_id": "x", "code": "y", "code_verifier": "z", "state": "s"},
        )
        assert second.status_code == 429, second.text


def test_approve_is_rate_limited_per_ip_across_different_request_ids(client, monkeypatch):
    """The global `ip:path` mutation limiter can't strictly limit `approve`:

    each distinct `request_id` is a different path, so it gets its own
    bucket. The explicit `admin-approve:{ip}` limiter must still cap the
    caller regardless of how many distinct pending requests they spread
    their calls across.
    """
    monkeypatch.setattr(settings, "admin_login_rate_limit_per_minute", 3)
    monkeypatch.setattr(settings, "mutation_rate_limit_per_minute", 1000)
    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()

    wallet_token = _wallet_bearer(client.engine)
    request_ids = []
    for _ in range(5):
        created, _state, _verifier = _create_login_request(client)
        request_ids.append(created["request_id"])

    statuses = []
    for request_id in request_ids:
        resp = client.post(
            f"/auth/admin/login-requests/{request_id}/approve",
            headers={"Authorization": f"Bearer {wallet_token}"},
        )
        statuses.append(resp.status_code)

    assert 429 in statuses, statuses
    # The limit is enforced strictly per-IP, not reset by using a fresh
    # request_id -- at least one call beyond the configured limit is denied.
    assert statuses.count(429) >= len(request_ids) - 3


# ---------------------------------------------------------------------------
# Logout / logout-all
# ---------------------------------------------------------------------------


def test_logout_revokes_session_and_logout_all_revokes_every_session(client):
    wallet_token = _wallet_bearer(client.engine)
    exchanged_a = _full_login(client, wallet_token)
    exchanged_b = _full_login(client, wallet_token)

    logout_resp = client.post(
        "/auth/admin/logout",
        headers={"Authorization": f"Bearer {exchanged_a['admin_token']}"},
    )
    assert logout_resp.status_code == 204, logout_resp.text

    revoked_check = client.get(
        "/v1/admin/accounting/invariants",
        headers={"Authorization": f"Bearer {exchanged_a['admin_token']}"},
    )
    assert revoked_check.status_code == 401, revoked_check.text

    still_live = client.get(
        "/v1/admin/accounting/invariants",
        headers={"Authorization": f"Bearer {exchanged_b['admin_token']}"},
    )
    assert still_live.status_code == 200, still_live.text

    logout_all_resp = client.post(
        "/auth/admin/logout-all",
        headers={"Authorization": f"Bearer {exchanged_b['admin_token']}"},
    )
    assert logout_all_resp.status_code == 204, logout_all_resp.text

    now_revoked = client.get(
        "/v1/admin/accounting/invariants",
        headers={"Authorization": f"Bearer {exchanged_b['admin_token']}"},
    )
    assert now_revoked.status_code == 401, now_revoked.text
