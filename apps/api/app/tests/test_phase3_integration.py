"""Phase 3 end-to-end integration: the trade-intent lifecycle through HTTP.

Where the per-task suites pin one seam each, this module proves the seams
compose. Every scenario drives the real ``POST /v1/runtime/trade-intents``
endpoint (and, where the lifecycle continues off a timer, the real paper-engine
jobs) and then reads the result back through the owner workspace, so a claim is
only asserted once it is visible the way an operator would see it.

The market is the one thing not fetched upstream: ``queries.get_rows_snapshot``
is replaced with a deterministic in-memory row (``install_market``) so a fill is
a function of the book that priced it and nothing else -- the same discipline
the job suite uses, extended across the HTTP boundary so the submit path and the
job path agree on the same book.

A note on the runtime-disconnect scenario. Driving the real monitor edge
(``runtime_health.transition_stale_deployments_once``) does three durable
things: it flips the deployment to ``disconnected``, it cancels the vault's
working orders, and it locks the vault close-only with reason ``disconnected``.
While the deployment itself is ``disconnected`` rule 4 (``rule_deployment_running``)
rejects *every* intent -- open or reduce -- with ``DEPLOYMENT_NOT_RUNNING``,
before rule 25 is ever reached. The reserved ``RUNTIME_DISCONNECTED`` code the
brief asks for is produced only when the close-only lock is the first rejection,
i.e. once the runtime has *reconnected* (deployment back to ``running``) while
the disconnect close-only lock still stands. The test therefore drives the edge,
asserts its durable consequences, then simulates the reconnect a resumed
heartbeat would perform and asserts the open/reduce split. This mirrors the
documented behaviour of ``_map_reserved_codes`` (see
``test_phase3_trade_intents.test_disconnected_close_only_maps_rejection_to_runtime_disconnected``).
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.jobs import paper_engine, runtime_health
from app.main import app
from app.models import (
    AgentDeployment,
    Market,
    MarketSnapshot,
    StrategyAgent,
    UserSession,
    Venue,
)
from app.services import queries
from app.services.auth import _hash
from app.v1 import sse
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    Fill,
    Order,
    Position,
    RiskDecision,
    RuntimeEvent,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
    VaultRiskState,
)


OWNER = "0x" + "a" * 40
OWNER_TOKEN = "phase3-integration-owner-token"
SCOPES = ["market:read", "positions:read", "risk:read", "trade:propose"]


# --- market cache stand-in (shared with the job suite's discipline) --------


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
    now = datetime.now(timezone.utc)
    return {
        "symbol": market,
        "market_id": f"paper:{market}",
        "venue_slug": "hyperliquid",
        "price": Decimal(price),
        "age_seconds": None if stale else 0.0,
        "stale": stale,
        "timestamp": now,
        "orderbook_timestamp": now,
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
        "X-Purp-Runtime-Version": "phase3-integration-test/1.0",
        "X-Purp-Agent-Version": "1",
        "Idempotency-Key": key,
    }


def _owner_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {OWNER_TOKEN}"}


def _intent(**overrides) -> dict:
    payload = {
        "client_intent_id": "ci-int-1",
        "market": "BTC-PERP",
        "action": "open",
        "side": "long",
        "notional_usd": "100",
        "reason": "phase 3 integration",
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
            name="Phase 3 Integration Cat",
            slug="phase3-integration-cat",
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
            name="Phase 3 Integration Vault",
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
            spec_hash="phase3-integration-spec",
            owner_address=OWNER,
            idempotency_key="phase3-integration-deployment",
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
        session.add(
            UserSession(
                address=OWNER,
                token_hash=_hash(OWNER_TOKEN),
                scopes="account:read,account:trade",
                expires_at=now + timedelta(hours=1),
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
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-integration-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 12)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module
    import app.v1.routes as v1_routes

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    monkeypatch.setattr(v1_routes, "engine", engine, raising=False)
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    value.runtime_headers = lambda key: _runtime_headers(seeded["credential"], key)
    yield value
    value.close()
    app.dependency_overrides.clear()


def _submit(client, key, **overrides):
    return client.post(
        "/v1/runtime/trade-intents",
        headers=client.runtime_headers(key),
        json=_intent(**overrides),
    )


def _positions(client) -> list[dict]:
    response = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/positions", headers=_owner_headers()
    )
    assert response.status_code == 200, response.text
    return response.json()


def _mint_ticket(client) -> str:
    response = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/stream-ticket",
        headers=_owner_headers() | {"Idempotency-Key": "phase3-int-ticket-0001"},
    )
    assert response.status_code == 200, response.text
    return response.json()["ticket"]


def _stream_event_rows(body: str) -> list[dict]:
    rows = []
    for line in body.splitlines():
        if line.startswith("data: "):
            rows.append(json.loads(line[len("data: "):]))
    return rows


# --- 1: intent -> fill -> position -> PnL visible in owner reads -----------


def test_intent_fill_position_and_moving_mark_change_owner_pnl(client, monkeypatch):
    response = _submit(client, "int-open-1")
    assert response.status_code == 201, response.text
    assert response.json()["order_id"] is not None

    positions = _positions(client)
    assert len(positions) == 1
    opened = positions[0]
    assert opened["market"] == "BTC-PERP"
    assert opened["status"] == "open"
    entry = Decimal(opened["entry_price"])
    baseline_pnl = Decimal(opened["unrealized_pnl"])

    # The mark moves well above entry off a fresh cache row; the re-mark job is
    # the only thing that touched the position between the two owner reads.
    install_market(monkeypatch, market_row(price="150", bid="149.5", ask="150.5"))
    with Session(client.engine) as session:
        moved = paper_engine.update_mark_prices(session, now=datetime.now(timezone.utc))
        session.commit()
    assert moved == 1

    after = _positions(client)[0]
    assert Decimal(after["mark_price"]) == Decimal("150")
    marked_pnl = Decimal(after["unrealized_pnl"])
    # A long marked up from ~entry shows a strictly larger, positive unrealized
    # PnL, close to quantity * (mark - entry) (quantization keeps it approximate).
    assert marked_pnl > baseline_pnl
    assert marked_pnl > Decimal("0")
    approx = Decimal(after["quantity"]) * (Decimal("150") - entry)
    assert abs(marked_pnl - approx) < Decimal("0.5")


# --- 2: rejected intent -> stable code, durable, owner sees it -------------


def test_rejected_intent_is_durable_and_visible_to_the_owner(client):
    with Session(client.engine) as session:
        limits = session.get(VaultRiskLimits, client.seeded["vault_id"])
        limits.max_order_notional = Decimal("50")
        session.add(limits)
        session.commit()

    response = _submit(client, "int-reject-1", notional_usd="100")
    assert response.status_code == 422
    assert response.json()["details"]["reason_code"] == "MAX_ORDER_EXCEEDED"

    # No order exists, and the owner workspace surfaces the rejected decision
    # with its stable code and requested/limit values.
    with Session(client.engine) as session:
        assert session.exec(select(Order)).all() == []

    decisions = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/risk-decisions", headers=_owner_headers()
    ).json()
    assert len(decisions["items"]) == 1
    row = decisions["items"][0]
    assert row["decision"] == "rejected"
    assert row["reason_code"] == "MAX_ORDER_EXCEEDED"
    assert Decimal(row["limit_value"]) == Decimal("50")
    assert Decimal(row["requested_value"]) == Decimal("100")


# --- 3: eight concurrent duplicates create exactly one order ---------------


def test_concurrent_duplicate_intents_create_exactly_one_order(tmp_path, monkeypatch):
    # A file-backed engine so eight real threads share one durable database; the
    # idempotency claim is the single serialization point that must admit one.
    # A file-backed engine with per-connection pooling (not StaticPool): each
    # worker thread's session takes its own SQLite connection, so their
    # transactions are genuinely concurrent rather than sharing one connection.
    engine = create_engine(
        f"sqlite:///{tmp_path / 'phase3-int-race.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "phase3-integration-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 12)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})
    seeded = _seed(engine)

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module
    import app.v1.routes as v1_routes

    main_module._mutation_windows.clear()
    main_module.runtime_rate_limiter._local.clear()
    monkeypatch.setattr(v1_routes, "engine", engine, raising=False)
    app.dependency_overrides[get_session] = override
    local = TestClient(app)
    try:
        payload = _intent()
        headers = _runtime_headers(seeded["credential"], "race-key-0001")

        def fire(_index):
            return local.post(
                "/v1/runtime/trade-intents", json=payload, headers=headers
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(fire, range(8)))

        created = [r for r in responses if r.status_code == 201]
        losers = [r for r in responses if r.status_code != 201]
        assert len(created) == 1, [r.status_code for r in responses]
        assert all(r.status_code == 409 for r in losers), [r.status_code for r in losers]

        with Session(engine) as session:
            assert len(session.exec(select(TradeIntent)).all()) == 1
            assert len(session.exec(select(RiskDecision)).all()) == 1
            assert len(session.exec(select(Order)).all()) == 1
    finally:
        local.close()
        app.dependency_overrides.clear()


# --- 4: runtime disconnect edge -------------------------------------------


def test_runtime_disconnect_cancels_orders_preserves_positions_and_gates_intents(
    client, monkeypatch
):
    # Open a market position, then rest a limit order so there is a clearly
    # working (non-terminal) order for the disconnect to cancel.
    assert _submit(client, "int-disc-open").status_code == 201
    resting = _submit(
        client,
        "int-disc-limit",
        client_intent_id="ci-disc-limit",
        action="open",
        side="long",
        order_type="limit",
        limit_price="90",
        notional_usd=None,
        quantity="1",
    )
    assert resting.status_code == 201, resting.text
    resting_order_id = resting.json()["order_id"]

    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = "degraded"
        deployment.last_heartbeat_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        session.add(deployment)
        session.commit()

    with Session(client.engine) as session:
        changed = runtime_health.transition_stale_deployments_once(session)
    assert changed == 1

    # Durable consequences of the edge: close-only(disconnected), the working
    # order cancelled, the position untouched.
    with Session(client.engine) as session:
        state = session.get(VaultRiskState, client.seeded["vault_id"])
        assert state.close_only is True
        assert state.close_only_reason == "disconnected"
        assert session.get(Order, resting_order_id).status == "cancelled"
        held = session.exec(select(Position)).one()
        assert held.status == "open"
    assert _positions(client)[0]["status"] == "open"

    # Simulate the runtime reconnecting: the heartbeat resumes and the
    # deployment returns to ``running`` while the disconnect close-only lock
    # still stands. Now rule 25 is the first rejection and the reserved code
    # surfaces; a reduce is always allowed through close-only.
    with Session(client.engine) as session:
        deployment = session.get(AgentDeployment, client.seeded["deployment_id"])
        deployment.status = "running"
        session.add(deployment)
        session.commit()

    blocked = _submit(
        client, "int-disc-open2", client_intent_id="ci-disc-open2", notional_usd="50"
    )
    assert blocked.status_code == 422
    assert blocked.json()["details"]["reason_code"] == "RUNTIME_DISCONNECTED"

    reduce = _submit(
        client,
        "int-disc-reduce",
        client_intent_id="ci-disc-reduce",
        action="reduce",
        side="long",
        notional_usd=None,
        quantity="0.1",
    )
    assert reduce.status_code == 201, reduce.text


# --- 5: a paused agent -- the runtime submits nothing, the owner closes ----


def test_paused_agent_blocks_runtime_reduce_but_owner_close_succeeds(client, monkeypatch):
    # A deterministic, fresh book so the owner close has a price to cross.
    install_market(monkeypatch, market_row())

    # Open a position while the agent is running, so there is risk to shed.
    assert _submit(client, "int-pause-open").status_code == 201
    assert _positions(client)[0]["status"] == "open"

    # Pause via the REAL owner path: transition_owner_deployment flips the
    # deployment to ``paused`` and the agent to ``paused`` in one move.
    pause = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/pause",
        headers=_owner_headers() | {"Idempotency-Key": "int-pause-key-0001"},
    )
    assert pause.status_code == 200, pause.text

    # A paused runtime may submit NOTHING -- not even a risk-reducing reduce.
    # The owner's pause revokes runtime authority at the auth gate, ahead of the
    # risk engine's rules 4/5/6 (deployment running / agent / vault not paused);
    # a paused runtime has no reduce path at all.
    reduce = _submit(
        client,
        "int-pause-reduce",
        client_intent_id="ci-pause-reduce",
        action="reduce",
        side="long",
        notional_usd=None,
        quantity="0.1",
    )
    assert reduce.status_code == 409, reduce.text
    assert reduce.json()["code"] == "DEPLOYMENT_UNAVAILABLE"

    # The owner's configured closing path works regardless of pause state: the
    # owner shutting down risk must never be trapped by their own pause.
    close = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/positions/BTC-PERP/close",
        headers=_owner_headers() | {"Idempotency-Key": "int-owner-close-0001"},
        json={"reason": "owner flattening on pause"},
    )
    assert close.status_code == 200, close.text
    body = close.json()
    assert body["action"] == "close"
    assert body["reduce_only"] is True
    assert body["status"] == "filled"
    assert Decimal(body["filled_quantity"]) > 0

    # The position is flattened, visible the way an operator would see it.
    closed = _positions(client)[0]
    assert closed["status"] == "closed"
    assert Decimal(closed["quantity"]) == Decimal("0")

    # The standard lifecycle events were emitted for the owner close, so SSE
    # shows it: an order.submitted, a fill, and the terminal position.closed.
    with Session(client.engine) as session:
        event_types = [
            row.event_type
            for row in session.exec(
                select(RuntimeEvent).order_by(RuntimeEvent.id)
            ).all()
        ]
    assert "runtime.order.submitted" in event_types
    assert "runtime.order.fill" in event_types
    assert "runtime.position.closed" in event_types


def test_owner_close_same_key_retry_after_full_flatten_replays_the_order(client, monkeypatch):
    """The canonical replay case: full close leaves nothing open, yet a retry
    with the same key must return the recorded order, not "no open position"."""
    install_market(monkeypatch, market_row())
    assert _submit(client, "int-replay-open").status_code == 201

    key = "int-owner-close-replay-01"
    first = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/positions/BTC-PERP/close",
        headers=_owner_headers() | {"Idempotency-Key": key},
        json={},
    )
    assert first.status_code == 200, first.text

    retry = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/positions/BTC-PERP/close",
        headers=_owner_headers() | {"Idempotency-Key": key},
        json={},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == first.json()["id"]

    # Exactly one order and one fill exist: the retry executed nothing.
    with Session(client.engine) as session:
        orders = session.exec(select(Order)).all()
        close_orders = [o for o in orders if o.action == "close"]
        assert len(close_orders) == 1
        fills = session.exec(select(Fill).where(Fill.order_id == close_orders[0].id)).all()
        assert len(fills) == 1

    # A DIFFERENT key after the flatten is honestly refused.
    fresh = client.post(
        f"/v1/agents/{client.seeded['agent_id']}/positions/BTC-PERP/close",
        headers=_owner_headers() | {"Idempotency-Key": "int-owner-close-replay-02"},
        json={},
    )
    assert fresh.status_code == 409, fresh.text


# --- 6: limit order rests via endpoint, crosses via job --------------------


def test_limit_order_rests_via_endpoint_and_crosses_on_the_job(client, monkeypatch):
    rested = _submit(
        client,
        "int-limit-1",
        action="open",
        side="long",
        order_type="limit",
        limit_price="90",
        notional_usd=None,
        quantity="1",
    )
    assert rested.status_code == 201, rested.text
    order_id = rested.json()["order_id"]
    # A buy limit at 90 does not cross the ~100 book: it rests, unfilled.
    with Session(client.engine) as session:
        order = session.get(Order, order_id)
        assert order.status == "submitted"
        assert session.exec(select(Position)).all() == []

    # The market falls to where a buy at 90 crosses the ask; the job fills it.
    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5"))
    with Session(client.engine) as session:
        filled = paper_engine.evaluate_pending_limit_orders(
            session, now=datetime.now(timezone.utc)
        )
        session.commit()
    assert filled == 1

    with Session(client.engine) as session:
        order = session.get(Order, order_id)
        assert order.status == "filled"
        position = session.exec(select(Position)).one()
        assert position.quantity == order.filled_quantity
        assert position.status == "open"


# --- 7: funding accrual applies to an open position ------------------------


def test_funding_accrual_applies_and_shows_in_owner_reads(client, monkeypatch):
    assert _submit(client, "int-funding-open").status_code == 201
    before = _positions(client)[0]
    realized_before = Decimal(before["realized_pnl"])

    install_market(monkeypatch, market_row(price="100", funding_rate="0.0001"))
    with Session(client.engine) as session:
        accrued = paper_engine.accrue_funding(session, now=datetime.now(timezone.utc))
        session.commit()
    assert accrued == 1

    after = _positions(client)[0]
    # A long pays funding: realized PnL moves strictly further negative by the
    # accrual (the opening fill already booked its fee into realized PnL).
    assert Decimal(after["realized_pnl"]) < realized_before


# --- 8: close intent realizes PnL, closes the position, settles cash -------


def test_close_intent_realizes_pnl_closes_position_and_settles_cash(client, monkeypatch):
    assert _submit(client, "int-close-open").status_code == 201
    with Session(client.engine) as session:
        vault = session.get(Vault, client.seeded["vault_id"])
        cash_after_open = Decimal(str(vault.cash_balance))

    # The market rises before the close, so flattening the long realizes a gain.
    install_market(monkeypatch, market_row(price="150", bid="149.5", ask="150.5"))
    close = _submit(
        client,
        "int-close-close",
        client_intent_id="ci-close-close",
        action="close",
        side="long",
        notional_usd=None,
    )
    assert close.status_code == 201, close.text

    positions = _positions(client)
    assert len(positions) == 1
    closed = positions[0]
    assert closed["status"] == "closed"
    assert Decimal(closed["quantity"]) == Decimal("0")
    assert Decimal(closed["realized_pnl"]) > Decimal("0")

    with Session(client.engine) as session:
        vault = session.get(Vault, client.seeded["vault_id"])
        # Settling a profitable close credits the vault's simulated cash.
        assert Decimal(str(vault.cash_balance)) > cash_after_open


# --- 9: SSE delivery of the full lifecycle ---------------------------------


def test_full_lifecycle_streams_in_order_over_sse(client, monkeypatch):
    monkeypatch.setattr(sse, "V1_STREAM_MAX_SECONDS", 0)
    ticket = _mint_ticket(client)

    assert _submit(client, "int-sse-1").status_code == 201

    stream = client.get(
        f"/v1/agents/{client.seeded['agent_id']}/events?ticket={ticket}"
    )
    assert stream.status_code == 200, stream.text
    event_types = [row["event_type"] for row in _stream_event_rows(stream.text)]

    assert event_types[:3] == [
        "runtime.intent.received",
        "runtime.risk.approved",
        "runtime.order.submitted",
    ]
    assert event_types[3] in {"runtime.order.fill", "runtime.order.partial_fill"}
    assert event_types[4] in {"runtime.position.opened", "runtime.position.changed"}
    assert "runtime.position.closed" not in event_types
