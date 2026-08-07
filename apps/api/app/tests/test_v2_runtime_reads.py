from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import (
    AgentDeployment,
    Market,
    MarketSnapshot,
    OrderbookSnapshot,
    StrategyAgent,
    Venue,
)
from app.services import queries
from app.v1.credentials import generate_agent_key
from app.v1.models import (
    AgentApiKey,
    AgentVersion,
    NavSnapshot,
    Position,
    User,
    Vault,
    VaultRiskLimits,
)
from app.v1.schemas import VaultRiskLimitsRequest


OWNER = "0x" + "6" * 40
ALL_READ_SCOPES = ["market:read", "vault:read", "positions:read", "risk:read"]


def _headers(credential: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {credential}",
        "X-Purp-Protocol-Version": "3.0",
        "X-Purp-SDK-Version": "0.3.0",
        "X-Purp-Runtime-Version": "runtime-reads-test/1.0",
        "X-Purp-Agent-Version": "1",
    }


@pytest.fixture()
def client(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(settings, "agent_key_pepper", "runtime-reads-pepper")
    monkeypatch.setattr(settings, "agent_key_pepper_version", 6)
    monkeypatch.setattr(settings, "agent_key_previous_peppers_json", "{}")
    monkeypatch.setattr(settings, "collect_interval_seconds", 300)
    monkeypatch.setattr(queries, "_cache", {"rows": None, "built_at": 0.0})

    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        user = User(wallet_address=OWNER)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Runtime Reads Cat",
            slug="runtime-reads-cat",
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
            name="Runtime Reads Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            capacity=Decimal("10000"),
            net_asset_value=Decimal("10123.5"),
        )
        session.add_all([version, vault])
        session.flush()
        agent.current_version_id = version.id
        agent.vault_id = vault.id
        limits = VaultRiskLimits(
            vault_id=vault.id,
            max_leverage=Decimal("2.5"),
            max_position_notional=Decimal("2500.25"),
            max_position_pct_nav=Decimal("0.25"),
            max_total_exposure_pct_nav=Decimal("1.5"),
            max_market_exposure_pct_nav=Decimal("0.5"),
            max_daily_loss_pct=Decimal("0.05"),
            max_drawdown_pct=Decimal("0.20"),
            max_order_notional=Decimal("500.5"),
            max_orders_per_minute=12,
            max_slippage_bps=25,
            minimum_liquidity=Decimal("100000"),
            allowed_markets=["BTC-PERP", "ETH-PERP", "DOGE-PERP"],
            allowed_order_types=["market", "limit"],
            cooldown_seconds=5,
        )
        nav = NavSnapshot(
            vault_id=vault.id,
            timestamp=now,
            cash_balance=Decimal("9123.5"),
            position_value=Decimal("1000"),
            net_assets=Decimal("10123.5"),
        )
        position = Position(
            vault_id=vault.id,
            agent_id=agent.id,
            market="BTC-PERP",
            side="long",
            quantity=Decimal("0.125"),
            entry_price=Decimal("60000.125"),
            mark_price=Decimal("61000.5"),
            notional=Decimal("7625.0625"),
            leverage=Decimal("1.5"),
            unrealized_pnl=Decimal("125.046875"),
            status="open",
        )
        deployment = AgentDeployment(
            agent_id=agent.id,
            route_version_id=None,
            agent_version_id=version.id,
            spec_hash="runtime-reads-spec",
            owner_address=OWNER,
            idempotency_key="runtime-reads-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add_all([agent, limits, nav, position, deployment, venue])
        session.flush()
        btc = Market(
            venue_id=venue.id,
            symbol="BTC-PERP",
            base_asset="BTC",
            quote_asset="USDC",
            market_type="perp",
        )
        eth = Market(
            venue_id=venue.id,
            symbol="ETH-PERP",
            base_asset="ETH",
            quote_asset="USDC",
            market_type="perp",
        )
        session.add_all([btc, eth])
        session.flush()
        for offset, price, volume in ((120, 60000.1, 80.5), (60, 60500.2, 90.25), (5, 61000.5, 100.75)):
            session.add(
                MarketSnapshot(
                    market_id=btc.id,
                    timestamp=now - timedelta(seconds=offset),
                    mark_price=price,
                    funding_rate=0.0001,
                    open_interest=1234.5,
                    volume_24h=volume,
                    price_change_24h=2.5,
                )
            )
        session.add(
            OrderbookSnapshot(
                market_id=btc.id,
                timestamp=now - timedelta(seconds=4),
                best_bid=60999.5,
                best_ask=61001.5,
                spread_bps=0.32786,
            )
        )
        session.commit()
        session.refresh(agent)
        session.refresh(version)
        session.refresh(vault)
        session.refresh(deployment)

        generated = generate_agent_key("paper", settings.pepper_registry)
        credential = AgentApiKey(
            agent_id=agent.id,
            deployment_id=deployment.id,
            key_prefix=generated.prefix,
            key_hash=generated.digest,
            scopes=ALL_READ_SCOPES,
            environment="restricted_live",
            digest_algorithm=generated.digest_algorithm,
            pepper_version=generated.pepper_version,
            credential_schema_version=generated.credential_schema_version,
            legacy_scope_version=1,
        )
        session.add(credential)
        session.commit()
        session.refresh(credential)
        seeded = {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
            "credential_id": credential.id,
            "credential": generated.plaintext,
            "btc_market_id": btc.id,
            "eth_market_id": eth.id,
        }

    def override():
        with Session(engine) as session:
            yield session

    import app.main as main_module

    main_module.runtime_rate_limiter._local.clear()
    app.dependency_overrides[get_session] = override
    value = TestClient(app)
    value.engine = engine
    value.seeded = seeded
    value.runtime_headers = _headers(generated.plaintext)
    yield value
    app.dependency_overrides.clear()


@pytest.fixture()
def query_counter(client):
    class Counter:
        count = 0

    counter = Counter()

    def count_query(*_args):
        counter.count += 1

    event.listen(client.engine, "before_cursor_execute", count_query)
    try:
        yield counter
    finally:
        event.remove(client.engine, "before_cursor_execute", count_query)


def test_context_omits_owner_and_uses_bounded_queries(client, query_counter):
    response = client.get("/v1/runtime/context", headers=client.runtime_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert "owner" not in response.text.lower()
    assert "secret" not in response.text.lower()
    assert body["agent_id"] == client.seeded["agent_id"]
    assert body["agent_name"] == "Runtime Reads Cat"
    assert body["agent_version_id"] == client.seeded["version_id"]
    assert body["deployment_id"] == client.seeded["deployment_id"]
    assert body["base_asset"] == "USDC"
    assert body["simulated_cash"] == "9123.500000000000000000"
    assert body["nav"] == "10123.500000000000000000"
    assert body["positions"][0]["quantity"] == "0.125000000000000000"
    assert body["risk_limits"]["max_leverage"] == "2.500000000000000000"
    assert body["allowed_markets"] == ["BTC-PERP", "DOGE-PERP", "ETH-PERP"]
    assert body["allowed_order_types"] == ["limit", "market"]
    assert body["compatibility"] == "SUPPORTED"
    assert body["close_only"] is False
    assert body["must_stop"] is False
    # The ninth query is the deliberate post-auth deployment-status recheck
    # that makes an owner pause revoke runtime reads without waiting for the
    # next credential authentication cycle.
    assert query_counter.count <= 9


@pytest.mark.parametrize(
    ("path", "required_scope"),
    [
        ("/v1/runtime/positions", "positions:read"),
        ("/v1/runtime/risk-limits", "risk:read"),
        ("/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=2", "market:read"),
    ],
)
def test_runtime_read_routes_enforce_their_exact_scope(client, path, required_scope):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        credential.scopes = [scope for scope in ALL_READ_SCOPES if scope != required_scope]
        session.add(credential)
        session.commit()

    response = client.get(path, headers=client.runtime_headers)

    assert response.status_code == 403
    assert response.json()["code"] == "SCOPE_DENIED"
    assert required_scope in response.json()["message"]


@pytest.mark.parametrize("missing_scope", ["vault:read", "positions:read", "risk:read"])
def test_context_requires_every_scope_for_the_data_it_contains(client, missing_scope):
    with Session(client.engine) as session:
        credential = session.get(AgentApiKey, client.seeded["credential_id"])
        credential.scopes = [scope for scope in ALL_READ_SCOPES if scope != missing_scope]
        session.add(credential)
        session.commit()

    response = client.get("/v1/runtime/context", headers=client.runtime_headers)

    assert response.status_code == 403
    assert response.json()["code"] == "SCOPE_DENIED"
    assert missing_scope in response.json()["message"]


def test_positions_and_risk_limits_are_safe_decimal_string_projections(client):
    positions = client.get("/v1/runtime/positions", headers=client.runtime_headers)
    limits = client.get("/v1/runtime/risk-limits", headers=client.runtime_headers)

    assert positions.status_code == 200, positions.text
    assert limits.status_code == 200, limits.text
    assert positions.json()[0]["market"] == "BTC-PERP"
    assert positions.json()[0]["entry_price"] == "60000.125000000000000000"
    assert "agent_id" not in positions.text
    assert "vault_id" not in positions.text
    assert limits.json()["vault_id"] == client.seeded["vault_id"]
    assert limits.json()["max_order_notional"] == "500.500000000000000000"
    assert "owner" not in limits.text.lower()


def test_market_data_reuses_generation_consistent_shared_cache(
    client, monkeypatch
):
    calls = 0
    original_get_rows_snapshot = queries.get_rows_snapshot
    with Session(client.engine) as session:
        original_get_rows_snapshot(session)  # warm the public cache before measuring

    def recording_get_rows_snapshot(session):
        nonlocal calls
        calls += 1
        return original_get_rows_snapshot(session)

    monkeypatch.setattr(queries, "get_rows_snapshot", recording_get_rows_snapshot)
    candle_queries: list[tuple[str, object]] = []

    def capture(_connection, _cursor, statement, parameters, _context, _executemany):
        lowered = statement.lower()
        if "from market_snapshots" in lowered and " order by " in lowered:
            candle_queries.append((lowered, parameters))

    event.listen(client.engine, "before_cursor_execute", capture)
    try:
        response = client.get(
            "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=2",
            headers=client.runtime_headers,
        )
    finally:
        event.remove(client.engine, "before_cursor_execute", capture)

    assert response.status_code == 200, response.text
    assert calls == 1
    assert candle_queries == []
    body = response.json()
    assert len(body) == 1
    assert body[0]["candles"] == []
    assert body[0]["market"] == "BTC-PERP"
    assert body[0]["mark_price"] == "61000.5"
    assert body[0]["bid"] == "60999.5"
    assert body[0]["ask"] == "61001.5"
    assert body[0]["funding_rate"] == "0.0001"
    assert body[0]["open_interest"] == "1234.5"
    assert body[0]["freshness"] == "fresh"


def test_candles_are_explicitly_unavailable_for_every_timeframe(client):
    one_minute = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=20",
        headers=client.runtime_headers,
    )
    one_hour = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1h&limit=20",
        headers=client.runtime_headers,
    )

    assert one_minute.status_code == 200, one_minute.text
    assert one_hour.status_code == 200, one_hour.text
    assert one_minute.json()[0]["timeframe"] == "1m"
    assert one_hour.json()[0]["timeframe"] == "1h"
    assert one_minute.json()[0]["candles"] == []
    assert one_hour.json()[0]["candles"] == []


def test_disallowed_market_is_rejected_before_shared_or_candle_reads(client, monkeypatch):
    called = False

    def forbidden_get_rows(_session):
        nonlocal called
        called = True
        raise AssertionError("shared cache must not be read before allowlist validation")

    monkeypatch.setattr(queries, "get_rows_snapshot", forbidden_get_rows)
    response = client.get(
        "/v1/runtime/market-data?markets=SOL-PERP&timeframe=1m&limit=20",
        headers=client.runtime_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "UNSUPPORTED_MARKET"
    assert response.json()["details"] == {"market": "SOL-PERP"}
    assert called is False


def test_allowed_market_without_cached_latest_data_is_explicitly_unavailable(client):
    response = client.get(
        "/v1/runtime/market-data?markets=ETH-PERP&timeframe=1m&limit=20",
        headers=client.runtime_headers,
    )

    assert response.status_code == 409
    assert response.json()["code"] == "MARKET_UNAVAILABLE"
    assert response.json()["details"] == {"market": "ETH-PERP"}


def test_stale_market_is_explicit(client):
    with Session(client.engine) as session:
        snapshots = session.exec(
            select(MarketSnapshot).where(
                MarketSnapshot.market_id == client.seeded["btc_market_id"]
            )
        ).all()
        stale_at = datetime.now(timezone.utc) - timedelta(seconds=1000)
        for snapshot in snapshots:
            snapshot.timestamp = stale_at
            session.add(snapshot)
        session.commit()
    queries._cache = {"rows": None, "built_at": 0.0}

    response = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=20",
        headers=client.runtime_headers,
    )

    assert response.status_code == 409
    assert response.json()["code"] == "MARKET_STALE"
    assert response.json()["details"]["market"] == "BTC-PERP"
    assert response.json()["details"]["freshness"] == "stale"


def test_aging_market_is_returned_with_explicit_freshness(client):
    with Session(client.engine) as session:
        snapshots = session.exec(
            select(MarketSnapshot).where(
                MarketSnapshot.market_id == client.seeded["btc_market_id"]
            )
        ).all()
        aging_at = datetime.now(timezone.utc) - timedelta(seconds=400)
        for snapshot in snapshots:
            snapshot.timestamp = aging_at
            session.add(snapshot)
        session.commit()
    queries._cache = {"rows": None, "built_at": 0.0}

    response = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=1",
        headers=client.runtime_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()[0]["freshness"] == "aging"
    assert 399 <= response.json()[0]["freshness_seconds"] <= 405


def test_freshness_includes_shared_cache_age(client, monkeypatch):
    with Session(client.engine) as session:
        rows = queries.refresh_rows_cache(session)
    cached = [dict(row) for row in rows]
    btc = next(row for row in cached if row["symbol"] == "BTC-PERP")
    btc["age_seconds"] = 700
    btc["stale"] = False
    monkeypatch.setattr(
        queries,
        "get_rows_snapshot",
        lambda _session: queries.RowsCacheSnapshot(
            rows=cached, age_seconds=100.0, generation=42
        ),
    )

    response = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=1",
        headers=client.runtime_headers,
    )

    assert response.status_code == 409
    assert response.json()["code"] == "MARKET_STALE"
    assert response.json()["details"]["freshness_seconds"] == 800


def test_cache_snapshot_rows_and_age_are_generation_consistent_under_refresh(
    monkeypatch,
):
    monkeypatch.setattr(
        queries,
        "_cache",
        {"rows": None, "built_at": 0.0, "generation": 0},
    )
    counter = 0

    def build_rows(_session):
        nonlocal counter
        counter += 1
        return [{"generation": counter}]

    monkeypatch.setattr(queries, "build_rows", build_rows)
    queries.refresh_rows_cache(None)
    stop = Event()
    started = Event()
    observations: list[tuple[int, int, float]] = []

    def read_repeatedly():
        while not stop.is_set():
            snapshot = queries.get_rows_snapshot(None)
            observations.append(
                (
                    snapshot.rows[0]["generation"],
                    snapshot.generation,
                    snapshot.age_seconds,
                )
            )
            started.set()

    reader = Thread(target=read_repeatedly)
    reader.start()
    assert started.wait(timeout=1)
    for _ in range(100):
        queries.refresh_rows_cache(None)
    stop.set()
    reader.join(timeout=1)

    assert observations
    assert not reader.is_alive()
    assert all(
        row_generation == generation and age >= 0
        for row_generation, generation, age in observations
    )


def test_stale_orderbook_quotes_are_omitted(client):
    with Session(client.engine) as session:
        orderbook = session.exec(
            select(OrderbookSnapshot).where(
                OrderbookSnapshot.market_id == client.seeded["btc_market_id"]
            )
        ).one()
        orderbook.timestamp = datetime.now(timezone.utc) - timedelta(seconds=1000)
        session.add(orderbook)
        session.commit()
    queries._cache = {"rows": None, "built_at": 0.0}

    response = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=1",
        headers=client.runtime_headers,
    )

    assert response.status_code == 200, response.text
    market = response.json()[0]
    assert market["mark_price"] == "61000.5"
    assert market["bid"] is None
    assert market["ask"] is None
    assert market["spread_bps"] is None


def test_cold_cache_and_multi_market_reads_remain_query_bounded(client):
    with Session(client.engine) as session:
        session.add(
            MarketSnapshot(
                market_id=client.seeded["eth_market_id"],
                timestamp=datetime.now(timezone.utc) - timedelta(seconds=5),
                mark_price=3500.25,
            )
        )
        session.commit()
    queries._cache = {"rows": None, "built_at": 0.0}
    statements: list[str] = []

    def capture(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.lower())

    event.listen(client.engine, "before_cursor_execute", capture)
    try:
        response = client.get(
            "/v1/runtime/market-data?markets=BTC-PERP,ETH-PERP&timeframe=5m&limit=500",
            headers=client.runtime_headers,
        )
    finally:
        event.remove(client.engine, "before_cursor_execute", capture)

    assert response.status_code == 200, response.text
    assert [item["market"] for item in response.json()] == ["BTC-PERP", "ETH-PERP"]
    per_market_candle_queries = [
        statement
        for statement in statements
        if "from market_snapshots" in statement
        and "where market_snapshots.market_id =" in statement
        and "order by market_snapshots.timestamp desc" in statement
    ]
    assert per_market_candle_queries == []
    # Includes the same post-auth deployment-status authority recheck.
    assert len(statements) <= 13


def test_market_query_is_bounded_to_500_rows_and_requested_market_count(client):
    too_large = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=1m&limit=501",
        headers=client.runtime_headers,
    )
    too_many = client.get(
        "/v1/runtime/market-data?markets=" + ",".join(["BTC-PERP"] * 21),
        headers=client.runtime_headers,
    )

    assert too_large.status_code == 422
    assert too_many.status_code == 422


def test_unsupported_timeframe_is_rejected_as_query_validation(client):
    response = client.get(
        "/v1/runtime/market-data?markets=BTC-PERP&timeframe=2m&limit=20",
        headers=client.runtime_headers,
    )

    assert response.status_code == 422
    assert response.json() == {
        "code": "VALIDATION_ERROR",
        "message": "Request validation failed",
        "request_id": response.headers["x-request-id"],
        "details": {"fields": ["timeframe"]},
    }


@pytest.mark.parametrize(
    ("query", "field"),
    [
        ("markets=&timeframe=1m&limit=20", "markets"),
        ("markets=BTC-PERP&timeframe=1m&limit=501", "limit"),
    ],
)
def test_runtime_query_validation_has_exact_stable_redacted_envelope(
    client, query, field
):
    response = client.get(
        f"/v1/runtime/market-data?{query}", headers=client.runtime_headers
    )

    assert response.status_code == 422
    assert response.json() == {
        "code": "VALIDATION_ERROR",
        "message": "Request validation failed",
        "request_id": response.headers["x-request-id"],
        "details": {"fields": [field]},
    }
    assert client.seeded["credential"] not in response.text


def test_management_allowlists_bound_count_and_item_length():
    valid = {
        "max_leverage": "2",
        "max_position_notional": "1000",
        "max_position_pct_nav": "0.2",
        "max_total_exposure_pct_nav": "1",
        "max_market_exposure_pct_nav": "0.5",
        "max_daily_loss_pct": "0.05",
        "max_drawdown_pct": "0.2",
        "max_order_notional": "500",
        "max_orders_per_minute": 10,
        "max_slippage_bps": 25,
        "minimum_liquidity": "1000",
        "allowed_markets": ["BTC-PERP"],
        "allowed_order_types": ["limit"],
        "cooldown_seconds": 5,
    }

    VaultRiskLimitsRequest(**valid)
    with pytest.raises(ValueError):
        VaultRiskLimitsRequest(**(valid | {"allowed_markets": ["M"] * 101}))
    with pytest.raises(ValueError):
        VaultRiskLimitsRequest(
            **(valid | {"allowed_markets": ["M" * 121]})
        )
    with pytest.raises(ValueError):
        VaultRiskLimitsRequest(
            **(valid | {"allowed_order_types": ["O" * 41]})
        )


def test_runtime_context_bounds_corrupt_legacy_allowlist_outputs(client):
    with Session(client.engine) as session:
        limits = session.exec(
            select(VaultRiskLimits).where(
                VaultRiskLimits.vault_id == client.seeded["vault_id"]
            )
        ).one()
        limits.allowed_markets = [f"M{i:03d}" for i in range(150)] + ["X" * 200]
        limits.allowed_order_types = [f"type-{i:02d}" for i in range(30)] + ["Y" * 80]
        session.add(limits)
        session.commit()

    response = client.get("/v1/runtime/context", headers=client.runtime_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["allowed_markets"]) == 100
    assert len(body["allowed_order_types"]) == 16
    assert max(map(len, body["allowed_markets"])) <= 120
    assert max(map(len, body["allowed_order_types"])) <= 40
    assert body["risk_limits"]["allowed_markets"] == body["allowed_markets"]
    assert body["risk_limits"]["allowed_order_types"] == body["allowed_order_types"]

    dropped_market = client.get(
        "/v1/runtime/market-data?markets=M149&timeframe=1m&limit=1",
        headers=client.runtime_headers,
    )
    assert dropped_market.status_code == 422
    assert dropped_market.json()["code"] == "UNSUPPORTED_MARKET"
