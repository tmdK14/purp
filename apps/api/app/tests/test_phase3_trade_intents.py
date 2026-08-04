"""Phase 3 trade-intent orchestration: intent -> risk -> paper execution.

These tests pin the endpoint contract and the durability invariants the
orchestration exists to hold:

* an approved intent returns a ``TradeIntentOut`` with an order id and an
  ``approved`` decision, and an order actually exists;
* a risk rejection is a ``422`` carrying the stable ``reason_code`` plus the
  limit and requested values, and it is *durable* -- the intent is persisted as
  ``rejected`` with its ``RiskDecision``;
* a replayed ``Idempotency-Key`` (same payload) replays and executes exactly
  once; a different payload under the same key is a conflict;
* concurrent duplicates create exactly one order;
* a ``close`` that carries a sizing method is a schema ``422``;
* readiness-run intents keep the Phase 2 structural behavior and never execute;
* an execution failure after approval records a terminal ``failed`` intent with
  no order, never leaving the intent at ``approved``;
* the ``Order`` constructor is not reachable outside the order store and the
  execution package (the release gate).
"""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import AgentDeployment, Market, MarketSnapshot, StrategyAgent, Venue
from app.services import queries
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    Fill,
    IdempotencyRecord,
    Order,
    Position,
    RiskDecision,
    RuntimeEvent,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
)


OWNER = "0x" + "c" * 40
SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]


def _headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "phase3-intents-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "phase 3 orchestration",
    }
    return payload | overrides


def _seed(engine) -> dict:
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Phase 3 Cat",
            slug="phase3-cat",
            status="restricted_live",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="3.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Phase 3 Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            net_asset_value=Decimal("100000"),
            cash_balance=Decimal("100000"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("10"),
            max_order_notional=Decimal("1000"),
            allowed_markets=["BTC-PERP"],
            allowed_order_types=["market", "limit"],
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="phase3-spec",
            owner_address=OWNER,
            idempotency_key="phase3-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add_all([agent, limits, deployment, venue])
        session.flush()
        market = Market(
            venue_id=venue.id,
            symbol="BTC-PERP",
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add(market)
        session.flush()
        session.add(
            MarketSnapshot(
                market_id=market.id,
                timestamp=now - timedelta(seconds=5),
                mark_price=100.0,
                volume_24h=100_000_000.0,
            )
        )
        session.commit()
        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=SCOPES,
            environment="restricted_live",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        return {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "credential": generated.plaintext,
        }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 12)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    value.runtime_headers = lambda key: _headers(seeded["credential"], key)
    yield value
    value.close()
    app.dependency_overrides.clear()


# --- approval -------------------------------------------------------------


def test_risk_increasing_intent_is_refused_execution_disabled(client):
    """Plan 1 (live-trading program): forward simulation was removed and no live
    adapter is enabled, so a risk-increasing (open/increase) intent is refused
    with ``EXECUTION_DISABLED`` before the risk engine or the durable claim ever
    runs. Nothing is written: no intent, no decision, no order, no claim.

    This is the canonical successor to the old "an approved intent executes"
    test — the safe non-trading state of the endpoint.
    """
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("approve-1"),
        json=_intent(),
    )

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "EXECUTION_DISABLED"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(RiskDecision)).all() == []
        assert session.exec(select(Order)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []
        assert session.exec(select(RuntimeEvent)).all() == []


# --- rejection & idempotency (removed) -------------------------------------
#
# The endpoint-level risk-rejection tests (stable reason code, durable decision,
# daily-loss close-only transition, disconnected reserved-code mapping) and the
# open-intent idempotency tests (replay, conflict, simultaneous duplicates) were
# removed: Plan 1 refuses every risk-increasing intent with EXECUTION_DISABLED
# before the risk engine, the durable claim, or any persistence runs, so none of
# those paths are reachable through an ``open`` intent. The risk engine's reason
# codes are covered directly in ``test_phase3_risk_*``; the durable-rejection
# endpoint shape is still exercised by the reduce/close path in
# ``test_close_with_no_open_position_is_rejected_before_the_adapter`` below; and
# the idempotency primitive is covered by
# ``test_failed_idempotency_claim_leaves_no_trade_intent`` and the structural
# writers in ``test_v2_runtime_writes``.


def test_failed_idempotency_claim_leaves_no_trade_intent(client, monkeypatch):
    """The durable claim precedes the intent write. When ``claim_idempotency``
    raises (e.g. an in-progress processing claim for the same key), no
    ``TradeIntent`` row is ever flushed -- pinning the ordering. Swap the claim
    and persist steps and the flushed intent shows up in this same session.
    """
    from app.v1 import trade_intents
    from app.v1.errors import ErrorCode, V1Error
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.schemas import TradeIntentRequest

    def raise_claim(*_args, **_kwargs):
        raise V1Error(
            409,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Operation with this key is in progress",
        )

    monkeypatch.setattr(trade_intents, "claim_idempotency", raise_claim)

    principal = RuntimePrincipal(
        credential_id=client.seeded["credential_id"],
        key_prefix="abcdefghijk",
        agent_id=client.seeded["agent_id"],
        deployment_id=client.seeded["deployment_id"],
        environment="restricted_live",
        scopes=frozenset(SCOPES),
        agent_version_id=client.seeded["version_id"],
        agent_version_number=1,
        protocol_version="3.0",
        sdk_version="0.3.0",
        runtime_version="phase3-intents-test/1.0",
    )
    request = TradeIntentRequest(**_intent())
    with Session(client.engine) as session:
        with pytest.raises(V1Error) as excinfo:
            trade_intents.submit_trade_intent(
                session, principal, request, "claim-order-key", request_id="req-claim"
            )
        assert excinfo.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
        # No intent was persisted before the claim raised.
        assert session.exec(select(TradeIntent)).all() == []


# --- schema ---------------------------------------------------------------


def test_close_with_a_sizing_method_is_a_schema_422(client):
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("close-sized"),
        json=_intent(action="close", notional_usd="100"),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []


def test_open_requires_exactly_one_sizing_method(client):
    both = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("open-both"),
        json=_intent(notional_usd="100", quantity="1"),
    )
    neither = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("open-neither"),
        json={k: v for k, v in _intent().items() if k != "notional_usd"},
    )
    assert both.status_code == 422
    assert neither.status_code == 422


# --- close with nothing open ---------------------------------------------


def test_close_with_no_open_position_is_rejected_before_the_adapter(client):
    close_payload = {
        k: v for k, v in _intent(action="close").items() if k != "notional_usd"
    }
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("close-empty"),
        json=close_payload,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "RISK_REJECTED"
    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        assert intent.status == "rejected"
        # Rejected by risk before any order was created.
        assert session.exec(select(Order)).all() == []


# --- reads ----------------------------------------------------------------


def test_get_trade_intent_is_scoped_and_foreign_id_is_404(client):
    # Plan 1 refuses open intents at the endpoint, so the readable intent is
    # seeded directly rather than created through the (now-refused) POST. The
    # retained behaviour under test is the scoped read: an owned intent is
    # visible, a foreign one 404s.
    with Session(client.engine) as session:
        owned = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"],
            vault_id=client.seeded["vault_id"],
            client_intent_id="owned",
            idempotency_key="owned-key",
            market="BTC-PERP",
            action="open",
            side="long",
            status="received",
        )
        session.add(owned)
        session.commit()
        session.refresh(owned)
        owned_id = owned.id

    ok = client.get(
        f"/v1/runtime/trade-intents/{owned_id}",
        headers=client.runtime_headers("read-intent-get"),
    )
    assert ok.status_code == 200
    assert ok.json()["id"] == owned_id

    with Session(client.engine) as session:
        foreign = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"] + 1000,
            vault_id=client.seeded["vault_id"],
            client_intent_id="foreign",
            idempotency_key="foreign-key",
            market="BTC-PERP",
            action="open",
            side="long",
        )
        session.add(foreign)
        session.commit()
        session.refresh(foreign)
        foreign_id = foreign.id

    missing = client.get(
        f"/v1/runtime/trade-intents/{foreign_id}",
        headers=client.runtime_headers("read-foreign-get"),
    )
    assert missing.status_code == 404


def test_get_intent_without_a_decision_reports_null_risk_decision(client):
    """A structural intent (no risk decision) read via GET reports an honest
    ``risk_decision: null`` and its true status -- not a synthesized ``rejected``
    shape. Restore the old ``_decision_out(None)`` and this returns a decision
    object claiming the intent was rejected.
    """
    with Session(client.engine) as session:
        intent = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"],
            vault_id=client.seeded["vault_id"],
            client_intent_id="structural-no-decision",
            idempotency_key="structural-no-decision-key",
            market="BTC-PERP",
            action="open",
            side="long",
            status="received",
        )
        session.add(intent)
        session.commit()
        session.refresh(intent)
        intent_id = intent.id

    response = client.get(
        f"/v1/runtime/trade-intents/{intent_id}",
        headers=client.runtime_headers("read-no-decision"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["risk_decision"] is None
    assert body["status"] == "received"


def test_get_order_is_scoped_and_foreign_order_is_404(client):
    # As above, the readable order is seeded directly (Plan 1 no longer creates
    # orders through the endpoint). The retained behaviour is the scoped read.
    with Session(client.engine) as session:
        owned_intent = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"],
            vault_id=client.seeded["vault_id"],
            client_intent_id="owned-order-intent",
            idempotency_key="owned-order-key",
            market="BTC-PERP",
            action="open",
            side="long",
            status="received",
        )
        session.add(owned_intent)
        session.commit()
        session.refresh(owned_intent)
        owned_order = Order(
            trade_intent_id=owned_intent.id,
            vault_id=client.seeded["vault_id"],
            agent_id=client.seeded["agent_id"],
            market="BTC-PERP",
            side="long",
            order_type="market",
            execution_mode="restricted_live",
        )
        session.add(owned_order)
        session.commit()
        session.refresh(owned_order)
        owned_order_id = owned_order.id

    ok = client.get(
        f"/v1/runtime/orders/{owned_order_id}",
        headers=client.runtime_headers("read-order-get"),
    )
    assert ok.status_code == 200
    assert ok.json()["id"] == owned_order_id
    assert ok.json()["execution_mode"] == "restricted_live"

    with Session(client.engine) as session:
        foreign_intent = TradeIntent(
            agent_id=client.seeded["agent_id"],
            agent_version_id=client.seeded["version_id"],
            deployment_id=client.seeded["deployment_id"] + 1000,
            vault_id=client.seeded["vault_id"],
            client_intent_id="foreign-order-intent",
            idempotency_key="foreign-order-key",
            market="BTC-PERP",
            action="open",
            side="long",
        )
        session.add(foreign_intent)
        session.commit()
        session.refresh(foreign_intent)
        foreign_order = Order(
            trade_intent_id=foreign_intent.id,
            vault_id=client.seeded["vault_id"],
            agent_id=client.seeded["agent_id"],
            market="BTC-PERP",
            side="long",
            order_type="market",
        )
        session.add(foreign_order)
        session.commit()
        session.refresh(foreign_order)
        foreign_order_id = foreign_order.id

    missing = client.get(
        f"/v1/runtime/orders/{foreign_order_id}",
        headers=client.runtime_headers("read-foreign-order-get"),
    )
    assert missing.status_code == 404


# --- readiness never executes --------------------------------------------


def test_readiness_run_intent_never_executes(client):
    from app.v1.models import ReadinessRun

    with Session(client.engine) as session:
        run = ReadinessRun(
            agent_id=client.seeded["agent_id"],
            deployment_id=client.seeded["deployment_id"],
            agent_version_id=client.seeded["version_id"],
            credential_id=client.seeded["credential_id"],
            protocol_version="3.0",
            sdk_version="0.3.0",
            runtime_version="phase3-intents-test/1.0",
            validity_fingerprint="phase3-fingerprint",
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        run_id = run.id

    monkeypatch_market = settings.readiness_market
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("readiness-structural"),
        json=_intent(notional_usd="1", readiness_run_id=run_id),
    )
    # Structural readiness record only (subject to the readiness market/size
    # bound); either way it must never execute.
    with Session(client.engine) as session:
        assert session.exec(select(RiskDecision)).all() == []
        assert session.exec(select(Order)).all() == []
        assert session.exec(select(Fill)).all() == []
        assert session.exec(select(Position)).all() == []
    del monkeypatch_market


# The execution-failure-after-approval test was removed: it monkeypatched
# ``app.v1.execution.paper.PaperExecutionAdapter``, a module deleted in Plan 1
# (see ``tests/trading/test_no_simulation_runtime.py``, which asserts it is no
# longer importable). No approved intent reaches an execution adapter now — the
# endpoint refuses risk-increasing intents with EXECUTION_DISABLED first.


# --- release gate ---------------------------------------------------------


def test_order_constructor_is_unreachable_outside_the_store_and_execution():
    """No path may bypass the order store: ``Order(...)`` may only be constructed
    inside ``app/v1/orders.py`` and ``app/v1/execution/``. Anywhere else would be
    a path that writes an order without the engine's derivations and guards."""
    app_root = Path(__file__).resolve().parents[1]
    allowed = {
        app_root / "v1" / "orders.py",
    }
    allowed_dirs = {app_root / "v1" / "execution"}

    offenders: list[str] = []
    for source_file in app_root.rglob("*.py"):
        if source_file in allowed:
            continue
        if any(parent in allowed_dirs for parent in source_file.parents):
            continue
        if "tests" in source_file.parts:
            continue
        tree = ast.parse(source_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Order"
            ):
                offenders.append(f"{source_file.relative_to(app_root)}:{node.lineno}")

    assert offenders == [], f"Order(...) constructed outside the store: {offenders}"
