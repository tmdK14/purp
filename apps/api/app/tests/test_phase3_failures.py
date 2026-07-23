"""Phase 3 failure and recovery: the invariants that hold when things break.

The happy-path suites prove the pipeline works; this module proves it fails
*safely*. Every scenario forces a fault -- a market-data outage, a backend
restart mid-flight, a job re-run, an out-of-order or duplicated fill, a
transaction failure, a client timeout -- and asserts the durable record is left
in exactly one of two honest states: the operation completed once, or it left no
partial trace at all. Nothing is ever half-applied.

The durable idempotency record is the backbone of the recovery story: a
completed claim carries the response the first execution produced, so a retry
after a crash or a timeout replays that record instead of executing again. The
tests that lean on this (restart mid-flight, timeout after acceptance) are the
ones most at risk of passing vacuously, so each is paired with a check that the
*resource count* did not grow on the retry -- a single execution is the property,
not merely a 409 status code.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.jobs import paper_engine
from app.main import app
from app.models import (
    AgentDeployment,
    Market,
    MarketSnapshot,
    StrategyAgent,
    Venue,
)
from app.services import queries
from app.v1 import trade_intents
from app.v1.credentials import generate_agent_key
from app.v1.execution.interface import OrderRequest, adapter_for
from app.v1.execution.model import BookQuote
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    Fill,
    IdempotencyRecord,
    Order,
    Position,
    PositionFundingAccrual,
    RiskDecision,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
)
from app.v1.money import q
from app.v1.runtime_auth import RuntimePrincipal
from app.v1.schemas import TradeIntentRequest


OWNER = "0x" + "b" * 40
SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]

NOW = datetime(2026, 7, 24, 12, 0, 0, tzinfo=timezone.utc)


# --- market cache stand-in -------------------------------------------------


def market_row(
    market="BTC-PERP",
    *,
    price="100",
    bid="99.5",
    ask="100.5",
    volume="100000000",
    funding_rate="0.0001",
    stale=False,
) -> dict:
    return {
        "symbol": market,
        "market_id": f"paper:{market}",
        "venue_slug": "hyperliquid",
        "price": Decimal(price),
        "age_seconds": None if stale else 0.0,
        "stale": stale,
        "timestamp": NOW,
        "orderbook_timestamp": NOW,
        "orderbook_age_seconds": 0.0,
        "best_bid": Decimal(bid),
        "best_ask": Decimal(ask),
        "spread_bps": Decimal("1"),
        "volume_24h": Decimal(volume),
        "funding_rate": None if funding_rate is None else Decimal(funding_rate),
    }


def install_market(monkeypatch, *rows: dict) -> None:
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


def _runtime_headers(credential: str, key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "2.0",
        "X-Purp-SDK-Version": "0.2.0",
        "X-Purp-Runtime-Version": "phase3-failures-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-fail-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "phase 3 failures",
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
            name="Phase 3 Failures Cat",
            slug="phase3-failures-cat",
            status="paper",
        )
        session.add(agent)
        session.flush()
        version = AgentVersion(
            agent_id=agent.id,
            version_number=1,
            runtime_protocol_version="2.0",
            activated_at=now,
        )
        vault = Vault(
            agent_id=agent.id,
            name="Phase 3 Failures Vault",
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
            spec_hash="phase3-failures-spec",
            owner_address=OWNER,
            idempotency_key="phase3-failures-deployment",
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
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-failures-pepper")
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
    value.runtime_headers = lambda key: _runtime_headers(seeded["credential"], key)
    yield value
    value.close()
    app.dependency_overrides.clear()


def _principal(seeded: dict) -> RuntimePrincipal:
    return RuntimePrincipal(
        credential_id=seeded["credential_id"],
        key_prefix="abcdefghijk",
        agent_id=seeded["agent_id"],
        deployment_id=seeded["deployment_id"],
        environment="paper",
        scopes=frozenset(SCOPES),
        agent_version_id=seeded["version_id"],
        agent_version_number=1,
        protocol_version="2.0",
        sdk_version="0.2.0",
        runtime_version="phase3-failures-test/1.0",
    )


def _submit(client, key, **overrides):
    return client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers(key),
        json=_intent(**overrides),
    )


# --- 1: market-data outage -> stale rejection, no order --------------------


def test_stale_market_data_is_a_durable_rejection_with_no_order(client, monkeypatch):
    # The cache is present but every quote is stale: rule 9 rejects with
    # STALE_MARKET_DATA. Unlike an absent market (a hard MARKET_UNAVAILABLE),
    # a stale rejection is a recorded fact -- the intent persists as rejected.
    install_market(monkeypatch, market_row(stale=True))

    response = _submit(client, "fail-stale-1")
    assert response.status_code == 422
    assert response.json()["code"] == "RISK_REJECTED"
    assert response.json()["details"]["reason_code"] == "STALE_MARKET_DATA"

    with Session(client.engine) as session:
        intent = session.exec(select(TradeIntent)).one()
        assert intent.status == "rejected"
        decision = session.exec(select(RiskDecision)).one()
        assert decision.reason_code == "STALE_MARKET_DATA"
        # The whole point: no order was ever created off stale data.
        assert session.exec(select(Order)).all() == []
        assert session.exec(select(Fill)).all() == []


def test_absent_market_rolls_back_with_nothing_durable(client, monkeypatch):
    # An empty cache is a harder outage: there is no book to reason about, so the
    # failure surfaces before any decision exists and the whole transaction is
    # discarded -- no intent, no claim, no order.
    install_market(monkeypatch)  # zero rows

    response = _submit(client, "fail-empty-1")
    assert response.status_code == 409
    assert response.json()["code"] == "MARKET_UNAVAILABLE"

    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []
        assert session.exec(select(Order)).all() == []


# --- 2: backend restart mid-flight -> the durable record replays -----------


def test_backend_restart_midflight_replays_the_recorded_response(client):
    key = "fail-restart-1"
    first = _submit(client, key)
    assert first.status_code == 201, first.text
    resource_id = str(
        first.json()["id"]
    )  # the trade-intent id the completed claim recorded

    with Session(client.engine) as session:
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.status == "completed"
        assert claim.resource_id == resource_id

    # A fresh client/session simulates the process restarting: no in-memory
    # state survives, only the durable idempotency record. The retry recognises
    # the completed claim and replays it rather than executing a second time.
    restarted = TestClient(app)
    try:
        replay = restarted.post(
            "/v1/runtime/trade-intents",
            headers=client.runtime_headers(key),
            json=_intent(),
        )
    finally:
        restarted.close()
    assert replay.status_code == 409
    assert replay.json()["code"] == "IDEMPOTENCY_REPLAY"

    # No second execution: still exactly one of everything.
    with Session(client.engine) as session:
        assert len(session.exec(select(TradeIntent)).all()) == 1
        assert len(session.exec(select(RiskDecision)).all()) == 1
        assert len(session.exec(select(Order)).all()) == 1
        assert len(session.exec(select(IdempotencyRecord)).all()) == 1


# --- 3: a job run twice leaves identical state -----------------------------


def test_composite_job_cycle_run_twice_leaves_identical_state(client, monkeypatch):
    # Set up work for three jobs at once: a resting limit that will cross (fill),
    # an open position (funding), and an overdue order (expiry). Then run the
    # whole cycle twice and prove the second pass over the settled world is a
    # byte-for-byte no-op across every table it touches.
    principal = _principal(client.seeded)
    with Session(client.engine) as session:
        vault = session.get(Vault, client.seeded["vault_id"])

        # An open market position for funding to accrue against.
        install_market(monkeypatch, market_row(price="100"))
        adapter = adapter_for(session, vault)
        open_intent = TradeIntent(
            agent_id=principal.agent_id,
            agent_version_id=principal.agent_version_id,
            deployment_id=principal.deployment_id,
            vault_id=vault.id,
            client_intent_id="fail-cycle-open",
            idempotency_key="fail-cycle-open-key",
            market="BTC-PERP",
            action="open",
            side="long",
            order_type="market",
        )
        session.add(open_intent)
        session.flush()
        adapter.submit_order(
            OrderRequest(
                intent=open_intent,
                book=BookQuote(
                    bid=q(Decimal("99")),
                    ask=q(Decimal("101")),
                    mark=q(Decimal("100")),
                    recent_volume=q(Decimal("100000000")),
                    synthetic=False,
                ),
                quantity=q(Decimal("1")),
                venue="paper",
                client_order_id="",
                filled_at=NOW,
            )
        )

        # A resting buy limit at 90 that a falling market will cross on the job.
        limit_intent = TradeIntent(
            agent_id=principal.agent_id,
            agent_version_id=principal.agent_version_id,
            deployment_id=principal.deployment_id,
            vault_id=vault.id,
            client_intent_id="fail-cycle-limit",
            idempotency_key="fail-cycle-limit-key",
            market="BTC-PERP",
            action="open",
            side="long",
            order_type="limit",
            limit_price=q(Decimal("90")),  # rests until the market falls to cross
            time_in_force="gtc",
        )
        session.add(limit_intent)
        session.flush()
        adapter.submit_order(
            OrderRequest(
                intent=limit_intent,
                book=BookQuote(
                    bid=q(Decimal("99")),
                    ask=q(Decimal("101")),
                    mark=q(Decimal("100")),
                    recent_volume=q(Decimal("100000000")),
                    synthetic=False,
                ),
                quantity=q(Decimal("1")),
                venue="paper",
                client_order_id="",
                filled_at=NOW,
            )
        )

        # An overdue non-terminal order for expiry to retire.
        expiring = Order(
            trade_intent_id=limit_intent.id,
            vault_id=vault.id,
            agent_id=principal.agent_id,
            market="BTC-PERP",
            side="long",
            action="open",
            order_type="limit",
            quantity=q(Decimal("1")),
            remaining_quantity=q(Decimal("1")),
            status="submitted",
            time_in_force="gtc",
            limit_price=q(Decimal("50")),
            expires_at=NOW - timedelta(minutes=1),
        )
        session.add(expiring)
        session.commit()
        expiring_id = expiring.id

    # The falling market crosses the resting 90 limit; funding rate is present.
    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5",
                                            funding_rate="0.0001"))

    with Session(client.engine) as session:
        first = paper_engine.run_paper_engine_cycle(session, now=NOW)
        session.commit()
    assert first["filled"] == 1
    assert first["funded"] >= 1
    assert first["expired"] == 1

    def snapshot(session, model):
        session.flush()
        columns = [getattr(model, name) for name in model.model_fields]
        return [tuple(row) for row in session.exec(select(*columns).order_by(model.id)).all()]

    with Session(client.engine) as session:
        after_first = {
            model.__name__: snapshot(session, model)
            for model in (Order, Fill, Position, Vault, PositionFundingAccrual)
        }

    with Session(client.engine) as session:
        second = paper_engine.run_paper_engine_cycle(session, now=NOW)
        session.commit()
    assert second["filled"] == 0
    assert second["funded"] == 0
    assert second["expired"] == 0

    with Session(client.engine) as session:
        after_second = {
            model.__name__: snapshot(session, model)
            for model in (Order, Fill, Position, Vault, PositionFundingAccrual)
        }
        assert session.get(Order, expiring_id).status == "expired"

    assert after_second == after_first


# --- 4: out-of-order and duplicate fills -> single application -------------


def test_out_of_order_and_duplicate_fills_apply_once_without_regression(client, monkeypatch):
    principal = _principal(client.seeded)
    install_market(monkeypatch, market_row(price="100"))
    with Session(client.engine) as session:
        vault = session.get(Vault, client.seeded["vault_id"])
        adapter = adapter_for(session, vault)
        intent = TradeIntent(
            agent_id=principal.agent_id,
            agent_version_id=principal.agent_version_id,
            deployment_id=principal.deployment_id,
            vault_id=vault.id,
            client_intent_id="fail-fill-limit",
            idempotency_key="fail-fill-limit-key",
            market="BTC-PERP",
            action="open",
            side="long",
            order_type="limit",
            limit_price=q(Decimal("90")),  # rests, unfilled
            time_in_force="gtc",
        )
        session.add(intent)
        session.flush()
        result = adapter.submit_order(
            OrderRequest(
                intent=intent,
                book=BookQuote(
                    bid=q(Decimal("99")),
                    ask=q(Decimal("101")),
                    mark=q(Decimal("100")),
                    recent_volume=q(Decimal("100000000")),
                    synthetic=False,
                ),
                quantity=q(Decimal("10")),
                venue="paper",
                client_order_id="",
                filled_at=NOW,
            )
        )
        order = session.get(Order, result.order_id)
        assert order.status == "submitted"

        from app.v1.orders import record_fill

        # Two genuine fills recorded out of sequence order (the later sequence
        # first), then the first fill re-delivered under its own id.
        second = record_fill(
            session, order, venue_fill_id="vf-2", quantity=q(Decimal("4")),
            price=q(Decimal("89")), fee=q(Decimal("0.1")), is_maker=True,
            filled_at=NOW, sequence=2,
        )
        first = record_fill(
            session, order, venue_fill_id="vf-1", quantity=q(Decimal("3")),
            price=q(Decimal("89")), fee=q(Decimal("0.1")), is_maker=True,
            filled_at=NOW, sequence=1,
        )
        assert second is not None and first is not None
        status_after_both = order.status
        filled_after_both = q(order.filled_quantity)

        # ``vf-2`` re-delivered: the store deduplicates and returns None, and
        # nothing about the order moves -- no double-count, no status regression.
        replay = record_fill(
            session, order, venue_fill_id="vf-2", quantity=q(Decimal("4")),
            price=q(Decimal("89")), fee=q(Decimal("0.1")), is_maker=True,
            filled_at=NOW, sequence=2,
        )
        assert replay is None
        session.flush()

        assert order.status == status_after_both
        # 3 + 4 applied exactly once; the duplicate added nothing.
        assert q(order.filled_quantity) == q(Decimal("7")) == filled_after_both
        assert len(session.exec(select(Fill).where(Fill.order_id == order.id)).all()) == 2


# --- 5: a transaction failure leaves no partial write ----------------------


def test_flush_failure_in_orchestration_leaves_no_partial_intent_or_order(
    client, monkeypatch
):
    # Force a database-shaped failure at the moment the decision would be
    # persisted -- after the intent has been flushed but before anything commits.
    # Because the orchestration commits exactly once, at the very end, any failure
    # before that commit must discard every staged row: no intent, no claim, no
    # decision, no order survives in a fresh session.
    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated flush failure mid-orchestration")

    monkeypatch.setattr(trade_intents, "persist_decision", boom)

    principal = _principal(client.seeded)
    request = TradeIntentRequest(**_intent())
    with Session(client.engine) as session:
        with pytest.raises(RuntimeError):
            trade_intents.submit_trade_intent(
                session, principal, request, "fail-flush-1", request_id="req-flush"
            )

    # A fresh session sees the durable truth: the uncommitted transaction left
    # nothing behind.
    with Session(client.engine) as session:
        assert session.exec(select(TradeIntent)).all() == []
        assert session.exec(select(IdempotencyRecord)).all() == []
        assert session.exec(select(RiskDecision)).all() == []
        assert session.exec(select(Order)).all() == []


# --- 6: timeout after acceptance -> the recorded body replays --------------


def test_timeout_after_acceptance_replays_the_accepted_result(client):
    key = "fail-timeout-1"
    # The intent is accepted and executed once; imagine the client's socket
    # timed out before it read this 201, so it never learned the outcome.
    accepted = _submit(client, key)
    assert accepted.status_code == 201, accepted.text
    intent_id = accepted.json()["id"]
    order_id = accepted.json()["order_id"]

    # The client retries the identical request. The durable idempotency record
    # replays the accepted result instead of executing a second time.
    retry = _submit(client, key)
    assert retry.status_code == 409
    assert retry.json()["code"] == "IDEMPOTENCY_REPLAY"

    with Session(client.engine) as session:
        # The recorded claim still points at the original resource, and there is
        # exactly one order -- the retry did not double-execute.
        claim = session.exec(select(IdempotencyRecord)).one()
        assert claim.resource_id == str(intent_id)
        orders = session.exec(select(Order)).all()
        assert len(orders) == 1
        assert orders[0].id == order_id
        assert len(session.exec(select(TradeIntent)).all()) == 1
