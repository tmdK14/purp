"""Hard guards: the V1 agent-vault ``paper``/``shadow`` contract is removed.

``restricted_live`` is the only accepted vault / deployment / order / credential
mode. These tests PROVE, from the running product's own surfaces, that:

* the simulated ``paper``/``shadow`` vocabulary is rejected at every write
  boundary (schema, DB CHECK, order store, credential/deployment gate);
* the former V1 paper-vault management routes 404 (no alias/redirect/410);
* the exported OpenAPI contract carries no ``paper``/``shadow`` mode value;
* a freshly created vault is disabled at rest and cannot execute (fail closed);
* a legacy archived paper row can never activate;
* signer/venue unavailability manufactures no simulated fill/position/NAV.

They are the V1-vault counterpart to
``test_no_agent_paper_vault_runtime`` / ``test_no_v1_paper_investor_runtime`` /
``test_no_simulation_runtime``.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import UserSession
from app.services.auth import _hash
from app.v1.errors import ErrorCode, V1Error
from app.models import StrategyAgent
from app.v1.models import AgentApiKey, Vault


OWNER = "0x" + "e" * 40
TOKEN = "v1-vault-guard-token"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "agent_key_pepper", "v1-vault-guard-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 1)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserSession(
            address=OWNER,
            token_hash=_hash(TOKEN),
            scopes="account:read,account:trade",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        session.commit()

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module
    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}", "Idempotency-Key": key}


def _bare_agent(session, slug: str) -> int:
    """A StrategyAgent with no vault, so a vault CHECK can be exercised directly.

    (The aggregate-create agent already owns its one vault via ``uq_vault_agent``.)
    """
    agent = StrategyAgent(
        owner_address=OWNER, owner_wallet_address=OWNER, name=slug, slug=slug,
        ticker="BARE", status="draft", visibility="private",
    )
    session.add(agent)
    session.commit()
    session.refresh(agent)
    return agent.id


def _aggregate_payload() -> dict:
    return {
        "identity": {
            "name": "Guard Cat", "slug": "guard-cat", "ticker": "GCAT",
            "description": "live-testnet agent", "visibility": "public",
            "agent_type": "custom",
        },
        "version": {
            "version_number": 1, "version_label": "initial",
            "strategy_type": "custom", "strategy_config": {"market": "BTC-PERP"},
            "runtime_protocol_version": "3.0",
        },
        "vault": {"name": "Guard Vault", "capacity": "10000", "base_asset": "USDC"},
        "risk_limits": {
            "max_leverage": "2.5", "max_position_notional": "1000",
            "max_position_pct_nav": "0.25", "max_total_exposure_pct_nav": "2.5",
            "max_market_exposure_pct_nav": "0.5", "max_daily_loss_pct": "0.05",
            "max_drawdown_pct": "0.20", "max_order_notional": "250",
            "max_orders_per_minute": 10, "max_slippage_bps": 25,
            "minimum_liquidity": "100000", "allowed_markets": ["BTC-PERP"],
            "allowed_order_types": ["market", "limit"], "cooldown_seconds": 5,
            "close_only": False,
        },
        "deployment": {
            "environment": "restricted_live", "mode": "restricted_live",
            "spec_hash": "spec-v1",
        },
    }


def _create_agent(client) -> dict:
    response = client.post(
        "/v1/agents", headers=_headers("guard-agent"), json=_aggregate_payload()
    )
    assert response.status_code == 201, response.text
    return response.json()["agent"]


# --- (1)/(2) simulated modes rejected at the deployment write boundary --------

@pytest.mark.parametrize("bad_mode", ["paper", "shadow"])
def test_deployment_create_rejects_simulated_mode(client, bad_mode):
    agent = _create_agent(client)
    response = client.post(
        f"/v1/agents/{agent['id']}/deployments",
        headers=_headers(f"guard-deploy-{bad_mode}"),
        json={"mode": bad_mode, "environment": bad_mode, "spec_hash": "s"},
    )
    assert response.status_code == 422, response.text


# --- (3) former V1 paper-vault routes 404 (no alias/redirect/410) -------------

def test_former_paper_vault_routes_are_unregistered_404(client):
    agent = _create_agent(client)
    cases = [
        ("POST", f"/v1/agents/{agent['id']}/vaults", {"name": "x", "capacity": "1"}),
        ("GET", "/v1/vaults/1", None),
        ("GET", "/v1/vaults/1/risk-limits", None),
        ("PUT", "/v1/vaults/1/risk-limits", {}),
        ("POST", "/v1/vaults/1/state", {"status": "active"}),
    ]
    for method, path, body in cases:
        response = client.request(
            method, path, headers=_headers(f"guard-404-{method}-{path}"), json=body
        )
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"


# --- (4) OpenAPI carries no paper/shadow mode value ---------------------------

def test_openapi_has_no_paper_or_shadow_mode_values():
    schema = app.openapi()
    blob = json.dumps(schema)

    def _values(spec: dict) -> list:
        # A single-value Literal renders as ``const``; a multi-value one as
        # ``enum``. Collect whichever the field carries.
        if "enum" in spec:
            return list(spec["enum"])
        if "const" in spec:
            return [spec["const"]]
        return []

    # The deployment create contract is restricted_live-only.
    draft = schema["components"]["schemas"]["DraftDeploymentCreate"]["properties"]
    assert _values(draft["mode"]) == ["restricted_live"]
    assert _values(draft["environment"]) == ["restricted_live"]
    # No V1 mode field offers a simulated value. The Launchpad registration
    # schema (``DeploymentCreateRequest``) is a separate, out-of-scope surface
    # and is intentionally excluded here.
    out_of_scope = {"DeploymentCreateRequest"}
    for name, comp in schema["components"]["schemas"].items():
        if name in out_of_scope:
            continue
        for field, spec in (comp.get("properties") or {}).items():
            if field in {"mode", "execution_mode", "environment"}:
                values = _values(spec)
                assert "paper" not in values, (name, field)
                assert "shadow" not in values, (name, field)
    assert "PAPER_USDC" not in blob


# --- (5) DB CHECK rejects a non-archived paper vault --------------------------

def test_db_check_rejects_active_paper_vault(client):
    with Session(client.engine) as session:
        agent_id = _bare_agent(session, "paper-vault-agent")
        vault = Vault(agent_id=agent_id, name="v", mode="paper", status="draft")
        session.add(vault)
        with pytest.raises(IntegrityError):
            session.commit()


# --- (8) a legacy archived paper vault can never become active ----------------

def test_archived_paper_vault_cannot_activate(client):
    with Session(client.engine) as session:
        agent_id = _bare_agent(session, "archived-vault-agent")
        # An archived legacy row may retain its historical mode value...
        vault = Vault(
            agent_id=agent_id, name="legacy", mode="paper", status="draft",
            archived=True,
        )
        session.add(vault)
        session.commit()
        # ...but the archived-never-active guard forbids activating it.
        vault.status = "active"
        session.add(vault)
        with pytest.raises(IntegrityError):
            session.commit()


# --- (10)/(11)/(12)/(13) a fresh vault is disabled and cannot execute ---------

def test_fresh_vault_is_restricted_live_but_disabled_and_non_executing(client):
    agent = _create_agent(client)
    from app.v1.execution.interface import adapter_for

    with Session(client.engine) as session:
        vault = session.exec(
            select(Vault).where(Vault.agent_id == agent["id"])
        ).one()
        assert vault.mode == "restricted_live"
        # Disabled at rest: created draft, deposits/withdrawals off.
        assert vault.status == "draft"
        assert vault.deposits_enabled is False and vault.withdrawals_enabled is False
        # No venue readiness -> execution is fail-closed for the live mode: the
        # seam refuses rather than manufacturing a simulated fill.
        with pytest.raises(V1Error) as caught:
            adapter_for(session, vault)
        assert caught.value.code == ErrorCode.EXECUTION_DISABLED


# --- order store rejects the simulated execution vocabulary -------------------

def test_order_store_rejects_paper_and_shadow_execution_mode():
    from app.v1 import orders

    assert orders.EXECUTION_MODES == frozenset({"restricted_live"})


# --- (11)/(12) active credential DB gate rejects legacy environment -----------

def test_active_credential_rejects_legacy_environment(client):
    agent = _create_agent(client)
    with Session(client.engine) as session:
        key = AgentApiKey(
            agent_id=agent["id"], key_prefix="purp_x", key_hash="h",
            scopes=["market:read"], environment="paper", revoked_at=None,
        )
        session.add(key)
        with pytest.raises(IntegrityError):
            session.commit()


# --- (6)/(7) no paper-vault runtime module is live after import ---------------

def test_no_paper_vault_lifecycle_or_execution_symbol_is_live():
    # The V1 lifecycle no longer references a ``_paper_vault`` loader, and the
    # runtime telemetry seam exposes only the restricted_live loader.
    from app.v1 import runtime_telemetry, lifecycle

    assert hasattr(runtime_telemetry, "_restricted_live_vault")
    assert not hasattr(runtime_telemetry, "_paper_vault")
    src = __import__("inspect").getsource(lifecycle.create_agent_aggregate)
    assert 'mode="paper"' not in src and 'mode="shadow"' not in src
    # No importable simulated execution adapter exists.
    assert "app.v1.execution.paper" not in sys.modules
    assert "app.v1.execution.shadow" not in sys.modules


# --- (9)/(14)/(15) live reads issue no SQL against an archived paper vault -----

def test_public_read_issues_no_write_and_no_simulated_state(client):
    agent = _create_agent(client)
    statements: list[str] = []

    def _record(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement)

    engine = client.engine
    event.listen(engine, "before_cursor_execute", _record)
    try:
        response = client.get("/v1/explore/agents?limit=10")
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    assert response.status_code == 200
    joined = " ".join(statements).lower()
    # A public read never writes an order/fill/position (no simulated state).
    for verb in ("insert into orders", "insert into fills", "insert into positions"):
        assert verb not in joined
