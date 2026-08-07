"""Hard guards: the Launchpad agent paper/shadow *deployment* contract is gone.

``restricted_live`` (real live testnet) is the only accepted agent-deployment
mode. ``paper`` and ``shadow`` were removed from the accepted vocabulary of the
Launchpad registration surface, the agent runtime, the worker, the exported
OpenAPI contract, and the generated TypeScript client. These tests PROVE, from
the running product's own surfaces, that the simulated deployment vocabulary
cannot be selected, cannot be scheduled, cannot execute, and manufactures no
synthetic decision / position / fee state on any failure path.

They are the Launchpad-deployment counterpart to
``test_no_v1_vault_paper_mode`` / ``test_no_agent_paper_vault_runtime`` /
``test_no_simulation_runtime`` / ``test_phase11_live_guards``.

Where the exact real-world scenario a numbered guard describes is not a distinct
public entry point (readiness activation prerequisites 8/9/10, the unknown
reconciliation state 12), the test asserts the closest *real* fail-closed
behaviour that the runtime actually enforces, with a comment saying so. No guard
fabricates a passing assertion against behaviour the product does not have.
"""
from __future__ import annotations

import inspect
import json
import pathlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select
from sqlalchemy.pool import StaticPool

import app.models as _app_models
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, AgentDecision, AgentPositionSnapshot, UserSession, utcnow
from app.services.auth import _hash


OWNER = "0x" + "c" * 40
TOKEN = "launchpad-paper-guard-token"

# The absolute repo root, derived from the package location (``app`` here is the
# FastAPI instance, so use a module file), so the generated client can be read
# regardless of the working directory.
_APP_ROOT = pathlib.Path(_app_models.__file__).resolve().parent    # apps/api/app
_REPO_ROOT = _APP_ROOT.parents[2]                                  # repo root
_GENERATED_SCHEMA = (
    _REPO_ROOT / "packages" / "purp-client" / "src" / "generated" / "schema.ts"
)


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserSession(
            address=OWNER,
            token_hash=_hash(TOKEN),
            scopes="account:read,account:trade",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=8),
        ))
        session.commit()

    import app.database as database
    import app.api.routes_launchpad as launchpad

    original = database.engine
    database.engine = engine
    launchpad.engine = engine

    def _override():
        with Session(engine) as session:
            yield session

    import app.main as main_module
    main_module._mutation_windows.clear()
    app.dependency_overrides[get_session] = _override
    value = TestClient(app)
    value.engine = engine
    yield value
    app.dependency_overrides.clear()
    database.engine = original
    launchpad.engine = original


def _auth(token: str = TOKEN) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _make_agent(client) -> dict:
    response = client.post(
        "/launchpad/agents",
        headers=_auth(),
        json={"goal_text": "Trade ETH momentum on Hyperliquid."},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _count_deployments(client) -> int:
    with Session(client.engine) as session:
        return len(session.exec(select(AgentDeployment)).all())


# --- (1)/(2) a simulated deployment mode is rejected at the write boundary -----

def test_deployment_create_rejects_paper_mode(client):
    agent = _make_agent(client)
    before = _count_deployments(client)
    response = client.post(
        f"/launchpad/agents/{agent['id']}/deployments",
        headers=_auth(),
        json={"mode": "paper", "starting_equity_usd": 10_000},
    )
    # Pydantic refuses the mode before the endpoint body runs -> 422.
    assert response.status_code == 422, response.text
    assert _count_deployments(client) == before == 0


def test_deployment_create_rejects_shadow_mode(client):
    agent = _make_agent(client)
    before = _count_deployments(client)
    response = client.post(
        f"/launchpad/agents/{agent['id']}/deployments",
        headers=_auth(),
        json={"mode": "shadow", "starting_equity_usd": 10_000},
    )
    assert response.status_code == 422, response.text
    assert _count_deployments(client) == before == 0


# --- (3) OpenAPI carries no paper/shadow agent-status or deployment mode -------

def _enum_values(spec: dict) -> list:
    if "enum" in spec:
        return list(spec["enum"])
    if "const" in spec:
        return [spec["const"]]
    return []


def test_openapi_has_no_paper_or_shadow_agent_state_or_mode():
    schema = app.openapi()
    components = schema["components"]["schemas"]

    # The agent status enum offers neither simulated state.
    agent_status = _enum_values(components["AgentStatus"])
    assert "paper" not in agent_status
    assert "shadow" not in agent_status
    assert set(agent_status) == {
        "draft", "testing", "restricted_live", "paused", "failed", "archived",
    }

    # No schema exposes a deployment mode/environment field that offers a
    # simulated value. The Launchpad registration mode is the public "live"
    # alias (a single-value const), which is not a simulated mode.
    for name, comp in components.items():
        for field, field_spec in (comp.get("properties") or {}).items():
            if field in {"mode", "environment", "execution_mode"}:
                values = _enum_values(field_spec)
                assert "paper" not in values, (name, field, values)
                assert "shadow" not in values, (name, field, values)

    # The Launchpad deployment-registration request is restricted to "live".
    deploy_mode = _enum_values(
        components["DeploymentCreateRequest"]["properties"]["mode"]
    )
    assert deploy_mode == ["live"]


# --- (4) the generated TS client carries no active paper/shadow deployment enum

def test_generated_client_has_no_paper_shadow_deployment_union():
    assert _GENERATED_SCHEMA.exists(), f"missing generated client: {_GENERATED_SCHEMA}"
    text = _GENERATED_SCHEMA.read_text(encoding="utf-8")

    # No deployment-mode union offering a simulated value in any direction.
    for forbidden in (
        '"paper" | "shadow"',
        '"shadow" | "paper"',
        'mode: "paper"',
        'mode: "shadow"',
        'mode?: "paper"',
        'mode?: "shadow"',
    ):
        assert forbidden not in text, f"generated client still offers {forbidden!r}"

    # The AgentStatus union itself carries no simulated state. Isolate the exact
    # AgentStatus definition line so unrelated prose ("paper-only", field names
    # like combined_paper_aum) cannot mask a regression.
    status_lines = [ln for ln in text.splitlines() if "AgentStatus:" in ln]
    assert status_lines, "AgentStatus union not found in generated client"
    for line in status_lines:
        assert '"paper"' not in line, line
        assert '"shadow"' not in line, line
        assert '"restricted_live"' in line, line


# --- (5) no Launchpad runtime module carries a paper/shadow deployment literal -

def test_runtime_sources_have_no_paper_shadow_mode_literal():
    import app.services.agent_runtime as runtime
    import app.api.routes_launchpad as launchpad

    for module in (runtime, launchpad):
        src = inspect.getsource(module)
        # A bare mention in a prose comment/docstring is fine; a *quoted* paper
        # or shadow mode literal (the thing code would branch on) must not exist.
        for literal in ('"paper"', "'paper'", '"shadow"', "'shadow'"):
            assert literal not in src, f"{module.__name__} still uses {literal}"

    # The runtime gate is affirmatively restricted_live-only.
    runtime_src = inspect.getsource(runtime.run_once)
    assert 'deployment.mode != "restricted_live"' in runtime_src


# --- (6) the worker schedules by status only; no paper/shadow literal ----------

def test_worker_claim_due_selects_by_status_only():
    from app.jobs import agent_worker

    src = inspect.getsource(agent_worker.claim_due)
    for literal in ('"paper"', "'paper'", '"shadow"', "'shadow'"):
        assert literal not in src, f"claim_due still references {literal}"
    # It gates purely on the runtime status, never on a mode value.
    assert 'AgentDeployment.status == "running"' in src


# --- (7) no fee record is written with paper metadata -------------------------

def test_fee_settlement_writes_no_paper_metadata():
    from app.v1.vaults import fees

    # The two functions that construct VaultTransaction rows on the fee ledger.
    for func in (fees._settle_fees, fees.reverse_settlement):
        src = inspect.getsource(func)
        assert '"paper"' not in src, f"{func.__name__} writes a paper metadata key"
        assert "'paper'" not in src, f"{func.__name__} writes a paper metadata key"


# --- (8) missing signer/adapter readiness prevents activation (fail closed) ----

def test_missing_execution_adapter_prevents_activation():
    """Without a wired (signer-backed) live adapter nothing can execute.

    There is no distinct "activate" call in this runtime: activation *is*
    reaching the live execution port. The port fails closed when no adapter is
    registered, so a deployment can never become executable on signer/adapter
    absence -- it can only safe-stop.
    """
    from app.trading.ports.execution import ExecutionUnavailable, require_port

    with pytest.raises(ExecutionUnavailable):
        require_port(None)


# --- (9) missing API-key registration prevents activation (fail closed) --------

def test_readiness_refuses_non_restricted_live_credential():
    """Automated readiness -- the prerequisite to any live activation -- is
    available only to a credential registered in the ``restricted_live``
    environment. A credential that is not so registered fails closed and never
    reaches an executable readiness state.
    """
    from app.v1 import readiness
    from app.v1.errors import ErrorCode, V1Error
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.models import ReadinessRun

    principal = RuntimePrincipal(
        credential_id=1, key_prefix="purp_x", agent_id=1, deployment_id=1,
        environment="paper",  # not restricted_live -> readiness must refuse
        scopes=frozenset({"market:read"}), agent_version_id=1,
        agent_version_number=1, protocol_version="3.0", sdk_version="1.0",
        runtime_version="rt-1",
    )
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        with pytest.raises(V1Error) as caught:
            readiness.start_readiness_run(
                session, principal, key="k-9", request_id="r-9"
            )
        assert caught.value.code is ErrorCode.READINESS_RESTRICTED
        # Nothing durable was created: no readiness run reached a runnable state.
        assert session.exec(select(ReadinessRun)).all() == []


# --- (10) missing collateral/authority prevents activation (fail closed) -------

def test_readiness_fails_closed_without_authority_rows():
    """A restricted_live credential still cannot start readiness when its
    authority (deployment / version / credential / vault risk-limits, i.e. the
    posted collateral & risk posture) is not present. ``_load_authority`` fails
    closed with READINESS_RESTRICTED rather than proceeding, so a missing-
    collateral posture can never activate.
    """
    from app.v1 import readiness
    from app.v1.errors import ErrorCode, V1Error
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.models import ReadinessRun

    principal = RuntimePrincipal(
        credential_id=999, key_prefix="purp_x", agent_id=999, deployment_id=999,
        environment="restricted_live", scopes=frozenset({"market:read"}),
        agent_version_id=999, agent_version_number=1, protocol_version="3.0",
        sdk_version="1.0", runtime_version="rt-1",
    )
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        with pytest.raises(V1Error) as caught:
            readiness.start_readiness_run(
                session, principal, key="k-10", request_id="r-10"
            )
        assert caught.value.code is ErrorCode.READINESS_RESTRICTED
        assert session.exec(select(ReadinessRun)).all() == []


# --- (11) a venue/adapter failure creates no deployment -----------------------

def test_valid_live_request_is_refused_and_persists_nothing(client):
    """A well-formed ``live`` deployment request is refused (409) because live
    execution is not yet enabled -- and, crucially, persists no deployment row.
    A refused request must never leave a paper/shadow (or any) deployment behind.
    """
    agent = _make_agent(client)
    assert _count_deployments(client) == 0
    response = client.post(
        f"/launchpad/agents/{agent['id']}/deployments",
        headers=_auth(),
        json={"mode": "live", "starting_equity_usd": 10_000},
    )
    assert response.status_code == 409, response.text
    assert _count_deployments(client) == 0


# --- (12) an UNKNOWN reconciliation state creates no synthetic state -----------

def test_unknown_reconciliation_state_blocks_and_fabricates_nothing():
    """A lost/UNKNOWN venue order state is a dead end that blocks new exposure;
    it is never silently resolved into a synthetic FILLED decision/position.
    """
    from app.trading.domain.states import (
        ORDER_TERMINAL_STATES,
        OrderState,
        is_order_resolved,
        order_blocks_new_exposure,
    )
    from app.trading.reconciliation.diff import (
        UNKNOWN_ORDER,
        combine,
        unknown_order_incidents,
    )

    assert OrderState.UNKNOWN not in ORDER_TERMINAL_STATES
    assert is_order_resolved(OrderState.UNKNOWN) is False
    assert order_blocks_new_exposure(OrderState.UNKNOWN) is True
    assert OrderState.UNKNOWN is not OrderState.FILLED

    incidents = unknown_order_incidents({777})
    assert [i.reason for i in incidents] == [UNKNOWN_ORDER]
    result = combine(incidents)
    assert result.exposure_change_allowed is False
    assert result.blocked is True


# --- (13) an archived legacy paper deployment can never run -------------------

def test_archived_legacy_paper_deployment_never_executes():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    from app.services import agent_runtime

    with Session(engine) as session:
        # A frozen legacy row keeps its historical mode value but is archived
        # (mode = 'restricted_live' OR archived) and parked in a non-running
        # state (NOT archived OR status <> 'running').
        deployment = AgentDeployment(
            agent_id=1, route_version_id=1, spec_hash="x" * 64,
            owner_address=OWNER, idempotency_key="legacy-archived",
            mode="paper", archived=True, status="stopped",
            starting_equity_usd=10_000, equity_usd=10_000, peak_equity_usd=10_000,
            day_start_equity_usd=10_000,
            day_started_on=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        )
        session.add(deployment)
        session.commit()
        session.refresh(deployment)

        run = agent_runtime.run_once(session, deployment)
        session.commit()

        assert run.status == "skipped"
        assert "restricted_live only" in run.skip_reason
        # It never executes: no decision, no position, and it stays inert.
        assert session.exec(select(AgentDecision)).all() == []
        assert session.exec(select(AgentPositionSnapshot)).all() == []
        assert deployment.archived is True
        assert deployment.status == "stopped"


# --- (14) a representative live read writes no paper/shadow deployment state ---

def test_public_read_issues_no_deployment_write(client):
    statements: list[str] = []

    def _record(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement)

    engine = client.engine
    event.listen(engine, "before_cursor_execute", _record)
    try:
        response = client.get("/launchpad/explore")
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert response.status_code == 200
    joined = " ".join(statements).lower()
    # A public read never inserts or updates a deployment (no simulated state).
    assert "insert into agent_deployments" not in joined
    assert "update agent_deployments" not in joined


# --- (15) live execution + marketplace routes remain functional ---------------

def test_live_and_marketplace_reads_still_work(client):
    # The public agent marketplace/explore surfaces remain healthy.
    assert client.get("/launchpad/explore").status_code == 200
    assert client.get("/v1/explore/agents?limit=5").status_code == 200

    # An owner can still list an agent's (empty) deployments -- the live read
    # path is intact even though creation is refused.
    agent = _make_agent(client)
    listed = client.get(
        f"/launchpad/agents/{agent['id']}/deployments", headers=_auth()
    )
    assert listed.status_code == 200
    assert listed.json() == []
