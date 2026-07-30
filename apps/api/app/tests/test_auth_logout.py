"""Tests for session logout / revocation (Phase 6 WS1, Task 5 - M1).

Covers: POST /auth/logout (revoke current session) and POST /auth/logout-all
(revoke every session for the caller's wallet). Once revoked, the token must
be rejected with 401 on subsequent requests (enforced by the existing
revoked_at check in services/auth.py:require_principal).
"""
from __future__ import annotations

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    yield value
    app.dependency_overrides.clear()


def _login(client: TestClient, wallet=None) -> str:
    """Run the real /auth/nonce + /auth/verify flow and return a session token."""
    wallet = wallet or Account.create()
    nonce_resp = client.post("/auth/nonce", json={"address": wallet.address})
    assert nonce_resp.status_code == 200, nonce_resp.text
    body = nonce_resp.json()
    signature = Account.sign_message(encode_defunct(text=body["message"]), wallet.key).signature.hex()
    verify_resp = client.post(
        "/auth/verify",
        json={"address": wallet.address, "nonce": body["nonce"], "signature": signature},
    )
    assert verify_resp.status_code == 200, verify_resp.text
    return verify_resp.json()["token"]


@pytest.fixture()
def wallet_session_token(client):
    return _login(client)


@pytest.fixture()
def two_sessions_same_wallet(client):
    wallet = Account.create()
    t1 = _login(client, wallet)
    t2 = _login(client, wallet)
    return t1, t2


def test_logout_revokes_current_session(client, wallet_session_token):
    h = {"Authorization": f"Bearer {wallet_session_token}"}
    assert client.get("/auth/me", headers=h).status_code == 200
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/auth/me", headers=h).status_code == 401  # revoked


def test_logout_all_revokes_every_session(client, two_sessions_same_wallet):
    t1, t2 = two_sessions_same_wallet
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {t2}"}).status_code == 200
    resp = client.post("/auth/logout-all", headers={"Authorization": f"Bearer {t1}"})
    assert resp.status_code == 204
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {t1}"}).status_code == 401
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {t2}"}).status_code == 401


def test_logout_requires_wallet_session(client):
    assert client.post("/auth/logout").status_code == 401


def test_logout_all_requires_wallet_session(client):
    assert client.post("/auth/logout-all").status_code == 401


def test_logout_is_idempotent_second_call_401_not_500(client, wallet_session_token):
    h = {"Authorization": f"Bearer {wallet_session_token}"}
    assert client.post("/auth/logout", headers=h).status_code == 204
    # Same (now-revoked) token is rejected up-front by require_principal, not
    # a 500 -- the endpoint's own idempotency only matters for a still-valid
    # token pointing at an already-revoked session row.
    second = client.post("/auth/logout", headers=h)
    assert second.status_code == 401


def test_logout_204_has_no_body_and_needs_no_privy_token(client, wallet_session_token):
    # Only the Purp opaque bearer is required -- logout revokes the Purp session and
    # must NOT require a Privy access/identity token. The 204 carries no body.
    h = {"Authorization": f"Bearer {wallet_session_token}"}  # no privy-id-token header
    resp = client.post("/auth/logout", headers=h)
    assert resp.status_code == 204
    assert resp.content == b""  # 204, empty body
    # and the session is genuinely revoked (no false success)
    assert client.get("/auth/me", headers=h).status_code == 401
