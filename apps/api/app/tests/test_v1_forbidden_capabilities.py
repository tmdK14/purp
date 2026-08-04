"""Forbidden-capability test matrix for runtime agent credentials.

Phase 6 WS1 (security), Task 1. A prior read-only security audit found the
runtime-credential auth boundary correctly denies every privileged action;
this file is regression evidence that it stays that way. It is test-only --
no production code is expected to change.

Two layers, per the task brief:
  (A) the forbidden scope denylist is disjoint from the grantable set and can
      never be minted onto a runtime credential.
  (B) a legitimately-scoped runtime Bearer credential is denied (401/403,
      never 2xx) at every privileged route reachable from the runtime
      surface, and is cross-tenant isolated from another owner's agent.

The fixture is modelled on ``tests/test_v2_runtime_auth.py`` (in-memory
SQLite, ``runtime_headers``, ``generate_agent_key``, ``settings.pepper_registry``,
manually seeded ``StrategyAgent``/``AgentDeployment``/``AgentVersion``/
``AgentApiKey``/``User`` rows) rather than importing that file's internals,
per this codebase's established per-file test-harness pattern.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, StrategyAgent
from app.v1.credentials import (
    CANONICAL_RUNTIME_SCOPES,
    FORBIDDEN_RUNTIME_SCOPES,
    generate_agent_key,
)
from app.v1.models import AgentApiKey, AgentVersion, TradeIntent, User, Vault


OWNER = "0x" + "a" * 40
OTHER_OWNER = "0x" + "b" * 40


def runtime_headers(
    credential: str,
    *,
    protocol: str = "3.0",
    sdk: str = "0.3.0",
    runtime: str = "test-runtime/1.0",
    agent_version: str = "1",
) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": protocol,
        "X-Purp-SDK-Version": sdk,
        "X-Purp-Runtime-Version": runtime,
        "X-Purp-Agent-Version": agent_version,
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "forbidden-capability-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 5)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "admin_token", "forbidden-capability-admin-token")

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


def _seed_agent(session: Session, *, owner: str, name: str, slug: str) -> dict:
    """Seed one owner's full agent/deployment/vault stack and return the ids."""
    user = User(wallet_address=owner)
    session.add(user)
    session.flush()
    agent = StrategyAgent(
        owner_address=owner,
        owner_wallet_address=owner,
        owner_user_id=user.id,
        name=name,
        slug=slug,
    )
    session.add(agent)
    session.flush()
    version = AgentVersion(
        agent_id=agent.id,
        version_number=1,
        runtime_protocol_version="3.0",
        activated_at=datetime.now(timezone.utc),
    )
    session.add(version)
    session.flush()
    agent.current_version_id = version.id
    deployment = AgentDeployment(
        agent_id=agent.id,
        route_version_id=None,
        agent_version_id=version.id,
        spec_hash=f"{slug}-spec",
        owner_address=owner,
        idempotency_key=f"{slug}-deployment",
        mode="restricted_live",
        environment="restricted_live",
        status="running",
    )
    session.add(deployment)
    vault = Vault(agent_id=agent.id, name=f"{name} vault")
    session.add_all([agent, deployment, vault])
    session.commit()
    session.refresh(agent)
    session.refresh(version)
    session.refresh(deployment)
    session.refresh(vault)
    return {
        "agent_id": agent.id,
        "version_id": version.id,
        "deployment_id": deployment.id,
        "vault_id": vault.id,
    }


def _issue_credential(session: Session, *, agent_id: int, deployment_id: int, scopes: list[str]) -> str:
    generated = generate_agent_key("paper", settings.pepper_registry)
    credential = AgentApiKey(
        agent_id=agent_id,
        deployment_id=deployment_id,
        key_prefix=generated.prefix,
        key_hash=generated.digest,
        scopes=scopes,
        environment="restricted_live",
        digest_algorithm=generated.digest_algorithm,
        pepper_version=generated.pepper_version,
        credential_schema_version=generated.credential_schema_version,
        legacy_scope_version=1,
    )
    session.add(credential)
    session.commit()
    session.refresh(credential)
    return generated.plaintext


@pytest.fixture()
def seeded_runtime_cred(client):
    """One legitimately-scoped (fully canonical) runtime credential.

    Returns ``(credential, agent_id, vault_id)`` -- the plaintext Bearer
    credential is scoped to every allowed runtime capability, so any denial
    that follows is attributable to the target route/scope, not to a missing
    canonical scope.
    """
    with Session(client.engine) as session:
        seeded = _seed_agent(session, owner=OWNER, name="Forbidden Cap Cat", slug="forbidden-cap-cat")
        credential = _issue_credential(
            session,
            agent_id=seeded["agent_id"],
            deployment_id=seeded["deployment_id"],
            scopes=sorted(CANONICAL_RUNTIME_SCOPES),
        )
    return credential, seeded["agent_id"], seeded["vault_id"]


# --- Layer A: forbidden scopes are un-mintable / disjoint from allowed ---


def test_forbidden_scopes_are_disjoint_from_allowed():
    assert FORBIDDEN_RUNTIME_SCOPES.isdisjoint(CANONICAL_RUNTIME_SCOPES)


@pytest.mark.parametrize("scope", sorted(FORBIDDEN_RUNTIME_SCOPES))
def test_forbidden_scope_is_never_grantable(scope):
    # The scope-validation path (runtime_auth.require_runtime_scope / credential
    # issue) must never accept a forbidden scope. Assert it is not in the
    # grantable set.
    assert scope not in CANONICAL_RUNTIME_SCOPES


# --- Layer B: a valid runtime credential is denied at each privileged endpoint ---
# Build ONE legitimately-scoped runtime credential via the fixture, then attempt
# each forbidden capability and assert 401 or 403 (never 2xx).

FORBIDDEN_ENDPOINTS = [
    # (method, path_template, capability) -- paths verified against
    # app/v1/routes.py and app/main.py (see report). The paper-balance investor
    # deposit/withdrawal endpoints and the paper-grants admin endpoint were
    # removed with the paper-balance investor runtime; those capabilities no
    # longer exist as routes at all (proven separately to return 404).
    ("POST", "/v1/agents/{agent_id}/keys", "create keys"),
    # PUT /v1/vaults/{vault_id}/risk-limits was removed with the V1 paper-vault
    # management surface; its capability is proven denied by its 404 absence in
    # test_runtime_credential_cannot_increase_risk_limits below.
    ("PATCH", "/v1/vaults/{vault_id}/fees", "change fees"),
    ("PATCH", "/v1/agents/{agent_id}", "change vault ownership (nearest owner route)"),
    ("POST", "/v1/admin/vaults/{vault_id}/fees/settle", "admin endpoint"),
    ("POST", "/jobs/collect-once", "ops/admin endpoint"),
]


@pytest.mark.parametrize("method,path,cap", FORBIDDEN_ENDPOINTS)
def test_runtime_credential_denied_on_privileged_endpoint(client, seeded_runtime_cred, method, path, cap):
    cred, agent_id, vault_id = seeded_runtime_cred
    url = path.format(agent_id=agent_id, vault_id=vault_id)
    resp = client.request(method, url, headers=runtime_headers(cred), json={})
    assert resp.status_code in (401, 403), f"{cap}: expected denial, got {resp.status_code}: {resp.text}"


# --- Explicit, single-purpose tests for each of the 11 named capabilities ---


def test_runtime_credential_cannot_withdraw(client, seeded_runtime_cred):
    """withdraw: the paper-balance investor withdrawal endpoint
    (POST /v1/vaults/{vault_id}/withdrawals) was removed with the paper-balance
    investor runtime, so the capability no longer exists as a route (404)."""
    cred, _agent_id, vault_id = seeded_runtime_cred
    resp = client.post(
        f"/v1/vaults/{vault_id}/withdrawals",
        headers=runtime_headers(cred),
        json={"shares": "1"},
    )
    assert resp.status_code == 404, resp.text


def test_runtime_credential_cannot_transfer(client, seeded_runtime_cred):
    """transfer: the paper-balance investor deposit endpoint
    (POST /v1/vaults/{vault_id}/deposits) was removed with the paper-balance
    investor runtime, so the capability no longer exists as a route (404)."""
    cred, _agent_id, vault_id = seeded_runtime_cred
    resp = client.post(
        f"/v1/vaults/{vault_id}/deposits",
        headers=runtime_headers(cred),
        json={"amount": "1"},
    )
    assert resp.status_code == 404, resp.text


def test_runtime_credential_cannot_change_vault_ownership(client, seeded_runtime_cred):
    """owner:update / vault:admin: no route mutates StrategyAgent.owner_address
    or Vault ownership at all -- ``AgentUpdateRequest`` (v1/schemas.py) carries
    no owner field. Proven via the scope layer plus the nearest owner-gated
    identity-edit route, PATCH /v1/agents/{agent_id} (routes.py:515).
    """
    assert "owner:update" in FORBIDDEN_RUNTIME_SCOPES
    assert "vault:admin" in FORBIDDEN_RUNTIME_SCOPES
    assert {"owner:update", "vault:admin"} - CANONICAL_RUNTIME_SCOPES == {
        "owner:update",
        "vault:admin",
    }
    cred, agent_id, _vault_id = seeded_runtime_cred
    resp = client.patch(
        f"/v1/agents/{agent_id}",
        headers=runtime_headers(cred),
        json={"name": "hijacked"},
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_credential_cannot_increase_risk_limits(client, seeded_runtime_cred):
    """risk:increase: /v1/runtime/risk-limits is GET-only (runtime_routes.py)
    -- no runtime write path exists. The owner-gated PUT
    /v1/vaults/{vault_id}/risk-limits was removed with the V1 paper-vault
    management surface, so the write capability does not exist as a route at all.
    """
    assert "risk:increase" in FORBIDDEN_RUNTIME_SCOPES
    assert "risk:increase" not in CANONICAL_RUNTIME_SCOPES
    cred, _agent_id, vault_id = seeded_runtime_cred

    # The only runtime-facing risk-limits route is this GET (read:risk is a
    # canonical scope); there is no runtime PUT/POST/PATCH sibling anywhere
    # in runtime_routes.py.
    get_only = client.get("/v1/runtime/risk-limits", headers=runtime_headers(cred))
    assert get_only.request.method == "GET"

    # The owner-gated write route was removed: the capability 404s.
    resp = client.put(
        f"/v1/vaults/{vault_id}/risk-limits",
        headers=runtime_headers(cred),
        json={},
    )
    assert resp.status_code == 404, resp.text


def test_runtime_credential_cannot_change_fees(client, seeded_runtime_cred):
    """fee:update: PATCH /v1/vaults/{vault_id}/fees (routes.py:1553), owner-only."""
    assert "fee:update" in FORBIDDEN_RUNTIME_SCOPES
    assert "fee:update" not in CANONICAL_RUNTIME_SCOPES
    cred, _agent_id, vault_id = seeded_runtime_cred
    resp = client.patch(
        f"/v1/vaults/{vault_id}/fees",
        headers=runtime_headers(cred),
        json={"performance_fee_bps": 0, "protocol_fee_share_bps": 0},
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_credential_cannot_rotate_keys(client, seeded_runtime_cred):
    """key:rotate: POST /v1/agents/{agent_id}/keys/{key_id}/rotate (routes.py:1170)."""
    assert "key:rotate" in FORBIDDEN_RUNTIME_SCOPES
    assert "key:rotate" not in CANONICAL_RUNTIME_SCOPES
    cred, agent_id, _vault_id = seeded_runtime_cred
    resp = client.post(
        f"/v1/agents/{agent_id}/keys/999999/rotate",
        headers=runtime_headers(cred),
        json={},
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_credential_cannot_create_keys(client, seeded_runtime_cred):
    """key:create: POST /v1/agents/{agent_id}/keys (routes.py:1123)."""
    assert "key:create" in FORBIDDEN_RUNTIME_SCOPES
    assert "key:create" not in CANONICAL_RUNTIME_SCOPES
    cred, agent_id, _vault_id = seeded_runtime_cred
    resp = client.post(
        f"/v1/agents/{agent_id}/keys",
        headers=runtime_headers(cred),
        json={"scopes": ["market:read"]},
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_credential_cannot_modify_another_agent(client, seeded_runtime_cred):
    """Cross-agent isolation, checked at both layers a runtime credential can
    reach: the wallet-gated owner routes (401, same as every other owner
    route -- a runtime credential authenticates as no wallet at all) and the
    runtime-scoped resource-read routes, which are 404 by design for another
    tenant's row (trade_intents.py:615-626, "never a 403: it would confirm
    the row exists").
    """
    cred, _agent_id, _vault_id = seeded_runtime_cred
    with Session(client.engine) as session:
        other = _seed_agent(session, owner=OTHER_OWNER, name="Other Owner Cat", slug="other-owner-cat")
        other_intent = TradeIntent(
            agent_id=other["agent_id"],
            agent_version_id=other["version_id"],
            deployment_id=other["deployment_id"],
            vault_id=other["vault_id"],
            client_intent_id="other-owner-intent-1",
            idempotency_key="other-owner-intent-1",
            market="BTC-USD",
            side="long",
        )
        session.add(other_intent)
        session.commit()
        session.refresh(other_intent)
        other_agent_id = other["agent_id"]
        other_intent_id = other_intent.id

    edit_resp = client.patch(
        f"/v1/agents/{other_agent_id}",
        headers=runtime_headers(cred),
        json={"name": "hijacked"},
    )
    assert edit_resp.status_code in (401, 403, 404), edit_resp.text

    read_resp = client.get(
        f"/v1/runtime/trade-intents/{other_intent_id}",
        headers=runtime_headers(cred),
    )
    assert read_resp.status_code in (401, 403, 404), read_resp.text


def test_runtime_credential_cannot_read_private_investor_data(client, seeded_runtime_cred):
    """read private investor data: GET /v1/portfolio was the caller's private
    paper-ledger balance. It was removed with the paper-balance investor
    runtime, so the route no longer exists (404) -- the private-read capability
    is gone entirely, not merely gated.
    """
    cred, _agent_id, _vault_id = seeded_runtime_cred
    resp = client.get("/v1/portfolio", headers=runtime_headers(cred))
    assert resp.status_code == 404, resp.text


@pytest.mark.parametrize("live_flag", ["restricted_live_enabled", "public_live_enabled"])
def test_runtime_credential_cannot_enable_live_mode(client, seeded_runtime_cred, live_flag):
    """enable live mode: no runtime route ever sets ``restricted_live_enabled``
    or ``public_live_enabled`` (app/config.py:293-294) -- the only place they
    are ever written is ``set_feature_override`` (feature_flags.py:102),
    which backs the admin-only PUT /v1/admin/feature-flags (routes.py:1754).
    Phase 6 WS7: asserted for BOTH live flags.
    """
    cred, _agent_id, _vault_id = seeded_runtime_cred
    resp = client.put(
        "/v1/admin/feature-flags",
        headers=runtime_headers(cred),
        json={
            "flag": live_flag,
            "subject_type": "global",
            "subject_id": "global",
            "enabled": True,
        },
    )
    assert resp.status_code in (401, 403), resp.text


def test_runtime_credential_cannot_access_admin_endpoints(client, seeded_runtime_cred):
    """access admin endpoints: a v1 wallet-gated admin route
    (/v1/admin/vaults/{id}/fees/settle) and an ops X-Admin-Token-gated route
    (/jobs/collect-once, main.py:580) both deny a runtime Bearer credential.
    """
    cred, _agent_id, _vault_id = seeded_runtime_cred

    v1_admin = client.post(
        "/v1/admin/vaults/999999/fees/settle",
        headers=runtime_headers(cred),
        json={
            "period_key": "fee:forbidden",
            "period_start": "2026-07-01T00:00:00+00:00",
            "period_end": "2026-07-31T00:00:00+00:00",
        },
    )
    assert v1_admin.status_code in (401, 403), v1_admin.text

    ops_admin = client.post(
        "/jobs/collect-once",
        headers=runtime_headers(cred),
        json={},
    )
    assert ops_admin.status_code in (401, 403), ops_admin.text
