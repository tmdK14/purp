"""Phase 6 WS2 Task 3: three explicit admin dependencies, retired ambiguous path.

Covers:
  - dual-credential rejection and type separation across auth boundaries
  - `require_principal` never mints an admin principal (source inspection)
  - allowlist re-check, including immediate loss of authority
  - identical, non-revealing failure bodies
  - regression: the pre-existing admin_router endpoints (+ /jobs/collect-once)
    still accept the machine admin token and still reject a wallet session
  - the generic feature-flags endpoint is now machine-admin only
"""
from __future__ import annotations

import inspect
import secrets
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import main
from app.config import settings
from app.database import get_session
from app.main import app
from app.models import StrategyAgent, UserSession
from app.services import auth as auth_mod
from app.services.auth import _hash
from app.v1 import routes as routes_mod
from app.v1.admin_credentials import mint_admin_session
from app.v1.models import Vault

ADMIN_TOKEN = "ws2-task3-machine-admin-token"
WALLET = "0x" + "a" * 40
OTHER_WALLET = "0x" + "b" * 40


async def _fake_collect_once(include_orderbook: bool = True) -> dict:  # noqa: ARG001
    return {
        "ok": True,
        "venues": [],
        "markets_seen": 0,
        "snapshots_written": 0,
        "scored": 0,
        "errors": [],
        "duration_seconds": 0.0,
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    monkeypatch.setattr(settings, "admin_token", ADMIN_TOKEN)
    monkeypatch.setattr(settings, "admin_addresses", WALLET)
    monkeypatch.setattr(settings, "admin_session_pepper", "ws2-task3-admin-pepper")
    monkeypatch.setattr(settings, "admin_session_pepper_version", 1)
    monkeypatch.setattr(settings, "admin_session_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_session_ttl_minutes", 15)
    monkeypatch.setattr(settings, "agent_key_pepper", "ws2-task3-runtime-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(main, "collect_once", _fake_collect_once)

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def _mint_admin_bearer(engine, *, wallet: str = WALLET, now: datetime | None = None) -> str:
    with Session(engine) as session:
        plaintext, _record = mint_admin_session(
            session, wallet_address=wallet, exchange_request_id=f"req-{secrets.token_hex(4)}", now=now,
        )
        return plaintext


def _mint_wallet_bearer(engine, *, address: str = WALLET) -> str:
    raw = "wallet-" + secrets.token_urlsafe(24)
    with Session(engine) as session:
        session.add(UserSession(
            address=address, token_hash=_hash(raw),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.commit()
    return raw


# ---------------------------------------------------------------------------
# Dual-credential and type separation
# ---------------------------------------------------------------------------


def test_both_credentials_presented_is_rejected(client):
    admin_token = _mint_admin_bearer(client.engine)
    resp = client.get(
        "/v1/admin/accounting/invariants",
        headers={"X-Admin-Token": ADMIN_TOKEN, "Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 401, resp.text


def test_user_session_token_cannot_reach_admin_route(client):
    wallet_token = _mint_wallet_bearer(client.engine)
    resp = client.post(
        "/v1/admin/vaults/999999/fees/settle",
        headers={"Authorization": f"Bearer {wallet_token}", "Idempotency-Key": "ws2-task3-key-1"},
        json={
            "period_key": "fee:ws2",
            "period_start": "2026-07-01T00:00:00+00:00",
            "period_end": "2026-07-31T00:00:00+00:00",
        },
    )
    assert resp.status_code == 401, resp.text


def test_admin_session_token_cannot_reach_app_route(client):
    """An AdminSession bearer must not authenticate a plain wallet-session route."""
    admin_token = _mint_admin_bearer(client.engine)
    resp = client.get("/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
    assert resp.status_code == 401, resp.text


def test_admin_session_token_cannot_reach_runtime_route(client):
    admin_token = _mint_admin_bearer(client.engine)
    resp = client.get(
        "/v1/runtime/positions", headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code in (401, 403), resp.text


def test_require_principal_never_mints_admin():
    src = inspect.getsource(auth_mod.require_principal)
    assert "is_admin=True" not in src
    assert "x_admin_token" not in src


# ---------------------------------------------------------------------------
# Allowlist
# ---------------------------------------------------------------------------


def test_non_allowlisted_wallet_denied(client):
    admin_token = _mint_admin_bearer(client.engine, wallet=OTHER_WALLET)
    resp = client.get(
        "/v1/admin/accounting/invariants", headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 401, resp.text


def test_address_removed_from_allowlist_is_denied_immediately(client, monkeypatch):
    """An existing, unexpired AdminSession loses authority the moment the
    wallet leaves the allowlist -- the recheck is live, not cached at mint time."""
    admin_token = _mint_admin_bearer(client.engine, wallet=WALLET)

    ok = client.get(
        "/v1/admin/accounting/invariants", headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert ok.status_code == 200, ok.text

    monkeypatch.setattr(settings, "admin_addresses", OTHER_WALLET)

    denied = client.get(
        "/v1/admin/accounting/invariants", headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert denied.status_code == 401, denied.text


# ---------------------------------------------------------------------------
# Non-revealing failures
# ---------------------------------------------------------------------------


def test_wrong_token_type_and_unknown_token_return_identical_bodies(client):
    wallet_token = _mint_wallet_bearer(client.engine)
    unknown_token = "purp_adm_" + secrets.token_urlsafe(8) + "_" + secrets.token_urlsafe(32)

    wrong_type = client.get(
        "/v1/admin/accounting/invariants", headers={"Authorization": f"Bearer {wallet_token}"},
    )
    unknown = client.get(
        "/v1/admin/accounting/invariants", headers={"Authorization": f"Bearer {unknown_token}"},
    )
    assert wrong_type.status_code == unknown.status_code == 401
    assert wrong_type.json() == unknown.json()


# ---------------------------------------------------------------------------
# Regression: pre-existing admin endpoints still work for machine admin
# ---------------------------------------------------------------------------


def _machine_request(client, method: str, path: str):
    headers = {"X-Admin-Token": ADMIN_TOKEN}
    kwargs: dict = {}
    if path == "/v1/admin/vaults/999999/fees/settle":
        headers["Idempotency-Key"] = "ws2-task3-regression-fee-settle"
        kwargs["json"] = {
            "period_key": "fee:ws2",
            "period_start": "2026-07-01T00:00:00+00:00",
            "period_end": "2026-07-31T00:00:00+00:00",
        }
    elif path == "/v1/admin/jobs/vault-accounting/run":
        headers["Idempotency-Key"] = "ws2-task3-regression-vault-accounting"
    elif path == "/v1/admin/feature-flags":
        headers["Idempotency-Key"] = "ws2-task3-regression-feature-flags"
        kwargs["json"] = {
            "flag": "paper_trading_enabled", "subject_type": "global",
            "subject_id": "global", "enabled": True,
        }
    return client.request(method, path, headers=headers, **kwargs)


def _wallet_request(client, method: str, path: str, wallet_token: str):
    headers = {"Authorization": f"Bearer {wallet_token}"}
    kwargs: dict = {}
    if path == "/v1/admin/vaults/999999/fees/settle":
        headers["Idempotency-Key"] = "ws2-task3-regression-wallet-fee-settle"
        kwargs["json"] = {
            "period_key": "fee:ws2",
            "period_start": "2026-07-01T00:00:00+00:00",
            "period_end": "2026-07-31T00:00:00+00:00",
        }
    elif path == "/v1/admin/jobs/vault-accounting/run":
        headers["Idempotency-Key"] = "ws2-task3-regression-wallet-vault-accounting"
    elif path == "/v1/admin/feature-flags":
        headers["Idempotency-Key"] = "ws2-task3-regression-wallet-feature-flags"
        kwargs["json"] = {
            "flag": "paper_trading_enabled", "subject_type": "global",
            "subject_id": "global", "enabled": True,
        }
    return client.request(method, path, headers=headers, **kwargs)


@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/admin/vaults/999999/fees/settle"),
    ("POST", "/v1/admin/jobs/vault-accounting/run"),
    ("GET", "/v1/admin/accounting/invariants"),
    ("PUT", "/v1/admin/feature-flags"),
    ("POST", "/jobs/collect-once"),
])
def test_existing_admin_endpoints_accept_machine_admin_and_reject_wallet(client, method, path):
    machine_resp = _machine_request(client, method, path)
    assert machine_resp.status_code not in (401, 403), (path, machine_resp.text)

    wallet_token = _mint_wallet_bearer(client.engine)
    wallet_resp = _wallet_request(client, method, path, wallet_token)
    assert wallet_resp.status_code in (401, 403), (path, wallet_resp.text)


# ---------------------------------------------------------------------------
# Whole-branch review fix: `_optional_principal` no longer mints an admin
# `Principal`; the two optional-visibility GET endpoints (agent, vault) take
# a separate, non-raising `_optional_machine_admin` dependency instead.
# ---------------------------------------------------------------------------


def test_optional_principal_never_constructs_admin_principal():
    """Source inspection: `_optional_principal` must never mint an admin
    `Principal` -- that ambiguous path is fully retired, including its last
    residual use of the shared `X-Admin-Token`."""
    src = inspect.getsource(routes_mod._optional_principal)
    assert "is_admin=True" not in src
    assert "admin_token" not in src
    assert "x_admin_token" not in src


def test_no_is_admin_true_construction_anywhere_in_routes():
    """Whole-file guarantee: `Principal(is_admin=True)` (or any `is_admin=True`
    construction) does not appear anywhere in `v1/routes.py`."""
    src = inspect.getsource(routes_mod)
    assert "is_admin=True" not in src


@pytest.fixture()
def agent_vault_client(client):
    with Session(client.engine) as session:
        private_agent = StrategyAgent(
            owner_address=WALLET,
            owner_wallet_address=WALLET,
            name="Private Agent",
            slug="ws2-review-fix-private-agent",
            visibility="private",
        )
        session.add(private_agent)
        session.commit()
        session.refresh(private_agent)

        vault = Vault(agent_id=private_agent.id, name="Private Vault", status="active")
        session.add(vault)
        session.commit()
        session.refresh(vault)

        client.seeded = {"agent_id": private_agent.id, "vault_id": vault.id}
    return client


def test_machine_admin_token_can_view_private_agent_and_vault(agent_vault_client):
    """The machine `X-Admin-Token` still grants read visibility into a
    private agent and its vault via the new `_optional_machine_admin`
    dependency -- pure mechanism refactor, same observable behavior."""
    client = agent_vault_client
    agent_id = client.seeded["agent_id"]
    vault_id = client.seeded["vault_id"]

    agent_resp = client.get(f"/v1/agents/{agent_id}", headers={"X-Admin-Token": ADMIN_TOKEN})
    assert agent_resp.status_code == 200, agent_resp.text
    assert agent_resp.json()["id"] == agent_id

    vault_resp = client.get(f"/v1/vaults/{vault_id}", headers={"X-Admin-Token": ADMIN_TOKEN})
    assert vault_resp.status_code == 200, vault_resp.text
    assert vault_resp.json()["id"] == vault_id


def test_wallet_for_different_owner_cannot_view_private_agent_or_vault(agent_vault_client):
    """A wallet session belonging to a different owner still cannot see the
    private agent/vault -- it falls through to the public-only/not-found
    result exactly as before."""
    client = agent_vault_client
    agent_id = client.seeded["agent_id"]
    vault_id = client.seeded["vault_id"]
    other_wallet_token = _mint_wallet_bearer(client.engine, address=OTHER_WALLET)
    headers = {"Authorization": f"Bearer {other_wallet_token}"}

    agent_resp = client.get(f"/v1/agents/{agent_id}", headers=headers)
    assert agent_resp.status_code == 404, agent_resp.text

    # A never-published private agent has no public projection either, so the
    # vault falls back to `_public_vault_out`, not a 404 -- but it must never
    # be the private, investor-account-bearing projection.
    vault_resp = client.get(f"/v1/vaults/{vault_id}", headers=headers)
    assert vault_resp.status_code == 200, vault_resp.text
    assert "cash_balance" not in vault_resp.json()


def test_invalid_machine_admin_token_does_not_widen_visibility(agent_vault_client):
    """An invalid `X-Admin-Token` must not widen visibility -- it is treated
    identically to no token at all (fail closed, never raise) by the
    optional-visibility GET endpoints."""
    client = agent_vault_client
    agent_id = client.seeded["agent_id"]
    vault_id = client.seeded["vault_id"]
    headers = {"X-Admin-Token": "not-the-admin-token"}

    agent_resp = client.get(f"/v1/agents/{agent_id}", headers=headers)
    assert agent_resp.status_code == 404, agent_resp.text

    vault_resp = client.get(f"/v1/vaults/{vault_id}", headers=headers)
    assert vault_resp.status_code == 200, vault_resp.text
    assert "cash_balance" not in vault_resp.json()


def test_generic_feature_flags_endpoint_rejects_human_admin(client):
    """Restricted to machine admin only (spec Amendment 4)."""
    admin_token = _mint_admin_bearer(client.engine)
    resp = client.put(
        "/v1/admin/feature-flags",
        headers={
            "Authorization": f"Bearer {admin_token}",
            "Idempotency-Key": "ws2-task3-human-feature-flags",
        },
        json={
            "flag": "paper_trading_enabled", "subject_type": "global",
            "subject_id": "global", "enabled": True,
        },
    )
    assert resp.status_code == 401, resp.text
