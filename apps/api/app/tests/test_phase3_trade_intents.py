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
            status="paper",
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
            mode="paper",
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
            mode="paper",
            environment="paper",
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
            environment="paper",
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


def test_approved_intent_returns_an_order_id_and_executes(client):
    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("approve-1"),
        json=_intent(),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["risk_decision"]["decision"] == "approved"
    assert body["risk_decision"]["reason_code"] == ""
    assert body["order_id"] is not None
    assert body["status"] in {"ordered", "completed"}
    with Session(client.engine) as session:
        order = session.exec(select(Order)).one()
        assert order.id == body["order_id"]
        assert order.execution_mode == "paper"
        decision = session.exec(select(RiskDecision)).one()
        assert decision.decision == "approved"
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.status == "completed"
        assert claim.response_status == 201


def test_approved_intent_emits_the_execution_event_chain(client):
    client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("approve-events"),
        json=_intent(),
    )
    with Session(client.engine) as session:
        types = {
            row.event_type for row in session.exec(select(RuntimeEvent)).all()
        }
    assert "runtime.intent.received" in types
    assert "runtime.risk.approved" in types
    assert "runtime.order.submitted" in types
    assert types & {"runtime.order.fill", "runtime.order.partial_fill"}
    assert types & {"runtime.position.opened", "runtime.position.changed"}


# --- rejection ------------------------------------------------------------


def test_rejected_intent_returns_stable_code_with_limit_and_requested(client):
    with Session(client.engine) as session:
        limits = session.get(VaultRiskLimits, client.seeded["vault_id"])
        limits.max_order_notional = Decimal("50")
        session.add(limits)
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("reject-1"),
        json=_intent(notional_usd="100"),
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "RISK_REJECTED"
    details = body["details"]
    assert details["reason_code"] == "MAX_ORDER_EXCEEDED"
    assert details["limit_value"] == "50.000000000000000000"
    assert details["requested_value"] == "100.000000000000000000"


def test_rejected_intent_is_durable_with_its_decision(client):
    with Session(client.engine) as session:
        limits = session.get(VaultRiskLimits, client.seeded["vault_id"])
        limits.max_order_notional = Decimal("50")
        session.add(limits)
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("reject-durable"),
        json=_intent(notional_usd="100"),
    )
    assert response.status_code == 422

    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        assert intent.status == "rejected"
        decision = session.exec(select(RiskDecision)).one()
        assert decision.decision == "rejected"
        assert decision.reason_code == "MAX_ORDER_EXCEEDED"
        assert decision.trade_intent_id == intent.id
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.status == "completed"
        assert claim.response_status == 422
        # A rejection is a recorded fact, not a failed execution: no order.
        assert session.exec(select(Order)).all() == []
        assert session.exec(select(RuntimeEvent).where(
            RuntimeEvent.event_type == "runtime.risk.rejected"
        )).all()


def test_daily_loss_rejection_flips_the_vault_close_only(client):
    from app.v1.models import NavSnapshot, VaultRiskState

    with Session(client.engine) as session:
        vault_id = client.seeded["vault_id"]
        limits = session.get(VaultRiskLimits, vault_id)
        limits.max_daily_loss_pct = Decimal("0.10")
        session.add(limits)
        # Anchor the day at a higher NAV and record a loss beyond the cap.
        state = VaultRiskState(
            vault_id=vault_id, day_start_nav=Decimal("100000"), peak_nav=Decimal("100000")
        )
        session.add(state)
        vault = session.get(Vault, vault_id)
        vault.net_asset_value = Decimal("50000")
        vault.cash_balance = Decimal("50000")
        session.add(vault)
        session.add(
            NavSnapshot(
                vault_id=vault_id,
                timestamp=datetime.now(timezone.utc),
                net_assets=Decimal("50000"),
                cash_balance=Decimal("50000"),
            )
        )
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("daily-loss"),
        json=_intent(notional_usd="100"),
    )
    assert response.status_code == 422
    assert response.json()["details"]["reason_code"] == "DAILY_LOSS_LIMIT"

    with Session(client.engine) as session:
        state = session.get(VaultRiskState, client.seeded["vault_id"])
        assert state.close_only is True
        assert state.close_only_reason == "daily_loss"


def test_disconnected_close_only_maps_rejection_to_runtime_disconnected(client):
    """A close-only vault whose reason is ``disconnected`` rejects a risk-
    increasing intent as ``RUNTIME_DISCONNECTED``, not the bare ``CLOSE_ONLY_MODE``
    rule 25 produces. The reserved code lives only on the mutable state row, so
    ``_map_reserved_codes`` re-labels it post-evaluation; drop that map and this
    test sees ``CLOSE_ONLY_MODE`` instead.
    """
    from app.v1.models import VaultRiskState

    with Session(client.engine) as session:
        vault_id = client.seeded["vault_id"]
        # Anchor the NAV so neither daily-loss nor drawdown fires first; the only
        # rule that should reject is rule 25 (close-only), which is then relabelled.
        session.add(
            VaultRiskState(
                vault_id=vault_id,
                close_only=True,
                close_only_reason="disconnected",
                day_start_nav=Decimal("100000"),
                peak_nav=Decimal("100000"),
            )
        )
        session.commit()

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("disconnected-1"),
        json=_intent(notional_usd="100"),
    )

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["code"] == "RISK_REJECTED"
    assert body["details"]["reason_code"] == "RUNTIME_DISCONNECTED"
    with Session(client.engine) as session:
        # The rejection is durable and carries the reserved code, not the raw one.
        decision = session.exec(select(RiskDecision)).one()
        assert decision.reason_code == "RUNTIME_DISCONNECTED"
        assert session.exec(select(Order)).all() == []


# --- idempotency ----------------------------------------------------------


def test_replayed_key_executes_exactly_once(client):
    headers = client.runtime_headers("replay-1")
    first = client.post("/v1/runtime/trade-intents", headers=headers, json=_intent())
    replay = client.post("/v1/runtime/trade-intents", headers=headers, json=_intent())

    assert first.status_code == 201
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"
    with Session(client.engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(Order)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


def test_same_key_different_payload_is_a_conflict(client):
    headers = client.runtime_headers("conflict-1")
    assert client.post(
        "/v1/runtime/trade-intents", headers=headers, json=_intent()
    ).status_code == 201
    conflict = client.post(
        "/v1/runtime/trade-intents", headers=headers, json=_intent(side="short")
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"


def test_simultaneous_duplicates_create_exactly_one_order(tmp_path, monkeypatch):
    from app.v1.runtime_auth import RuntimePrincipal
    from app.v1.errors import V1Error
    from app.v1.schemas import TradeIntentRequest
    from app.v1 import trade_intents

    engine = create_engine(
        f"sqlite:///{tmp_path / 'phase3-intent-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 12)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})
    seeded = _seed(engine)

    principal = RuntimePrincipal(
        credential_id=seeded["credential_id"],
        key_prefix="abcdefghijk",
        agent_id=seeded["agent_id"],
        deployment_id=seeded["deployment_id"],
        environment="paper",
        scopes=frozenset(SCOPES),
        agent_version_id=seeded["version_id"],
        agent_version_number=1,
        protocol_version="3.0",
        sdk_version="0.3.0",
        runtime_version="phase3-intents-test/1.0",
    )
    request = TradeIntentRequest(**_intent())
    start = Barrier(2)

    def write_once(_index):
        with Session(engine) as session:
            start.wait(timeout=10)
            try:
                out = trade_intents.submit_trade_intent(
                    session, principal, request, "race-key", request_id="req-race"
                )
                return out.status
            except V1Error as error:
                return error.code.value

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(write_once, range(2)))

    wins = [o for o in outcomes if o in {"ordered", "completed"}]
    losers = [o for o in outcomes if o not in {"ordered", "completed"}]
    assert len(wins) == 1, outcomes
    assert losers and all(
        code in {"IDEMPOTENCY_REPLAY", "IDEMPOTENCY_CONFLICT"} for code in losers
    ), outcomes
    with Session(engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(Order)).all()) == 1
        claims = session.exec(select(IdempotencyRecord)).all()
        assert len(claims) == 1
        assert claims[0].status == "completed"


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
        environment="paper",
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
    created = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("read-intent"),
        json=_intent(),
    ).json()
    ok = client.get(
        f"/v1/runtime/trade-intents/{created['id']}",
        headers=client.runtime_headers("read-intent-get"),
    )
    assert ok.status_code == 200
    assert ok.json()["id"] == created["id"]
    assert ok.json()["risk_decision"]["decision"] == "approved"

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
    created = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("read-order"),
        json=_intent(),
    ).json()
    ok = client.get(
        f"/v1/runtime/orders/{created['order_id']}",
        headers=client.runtime_headers("read-order-get"),
    )
    assert ok.status_code == 200
    assert ok.json()["id"] == created["order_id"]
    assert ok.json()["execution_mode"] == "paper"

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


# --- execution failure after approval ------------------------------------


def test_execution_failure_after_approval_records_terminal_failed(client, monkeypatch):
    from app.v1.execution.paper import PaperExecutionAdapter

    def boom(self, request):
        raise RuntimeError("adapter exploded")

    monkeypatch.setattr(PaperExecutionAdapter, "submit_order", boom)

    response = client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers("exec-fail"),
        json=_intent(),
    )
    assert response.status_code == 502
    assert response.json()["code"] == "EXECUTION_FAILED"

    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        # Never left at approved with no terminal outcome recorded.
        assert intent.status == "failed"
        # The decision is durable; the order never came into being.
        decision = session.exec(select(RiskDecision)).one()
        assert decision.decision == "approved"
        assert session.exec(select(Order)).all() == []
        types = {r.event_type for r in session.exec(select(RuntimeEvent)).all()}
        assert "runtime.risk.approved" in types
        assert "runtime.execution.failed" in types
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.status == "completed"
        assert claim.response_status == 502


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
