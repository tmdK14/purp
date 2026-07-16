from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.database import get_session
from app.main import app
from app.models import Market, MarketSnapshot, MetricScore, OrderbookSnapshot, Venue
from app.services import queries


def _client() -> TestClient:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        venue = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        session.add(venue)
        session.commit()
        session.refresh(venue)
        market = Market(
            venue_id=venue.id,
            symbol="SOL-PERP",
            base_asset="SOL",
            quote_asset="USD",
        )
        session.add(market)
        session.commit()
        session.refresh(market)
        session.add(MarketSnapshot(
            market_id=market.id,
            timestamp=now,
            mark_price=100.0,
            last_price=100.0,
            open_interest=1_000_000.0,
            open_interest_usd=100_000_000.0,
            volume_24h=1_000_000_000.0,
            funding_rate=0.0001,
            funding_interval_hours=8.0,
        ))
        session.add(OrderbookSnapshot(
            market_id=market.id,
            timestamp=now,
            spread_bps=2.0,
            depth_10bps_bid=1_000_000.0,
            depth_10bps_ask=1_000_000.0,
            depth_50bps_bid=5_000_000.0,
            depth_50bps_ask=5_000_000.0,
        ))
        session.add(MetricScore(
            market_id=market.id,
            timestamp=now,
            quality_score=85.0,
            interest_score=80.0,
            risk_score=75.0,
            liquidity_score=90.0,
            status_tags="Hot,Clean",
            explanation="Liquid market with active positioning.",
        ))
        session.commit()

    def override():
        with Session(engine) as session:
            queries.refresh_rows_cache(session)
            yield session

    app.dependency_overrides[get_session] = override
    return TestClient(app)


def test_agent_capabilities_are_explicitly_non_executing():
    client = TestClient(app)
    response = client.get("/agent/capabilities")
    assert response.status_code == 200
    assert response.json()["live_execution"] is False


def test_agent_plan_endpoint_returns_typed_policy_decision():
    client = _client()
    try:
        response = client.post(
            "/agent/markets/hyperliquid:SOL-PERP/plan",
            json={
                "side": "long",
                "account_equity_usd": 50_000,
                "signal_confidence": 0.5,
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["approved"] is True
        assert body["sizing"]["proposed_notional_usd"] == 2_500
        assert body["execution"]["enabled"] is False
        assert body["plan_id"].startswith("plan_")
    finally:
        app.dependency_overrides.clear()


def test_agent_market_feed_is_machine_readable():
    client = _client()
    try:
        response = client.get("/agent/markets?limit=5")
        assert response.status_code == 200
        body = response.json()
        assert body[0]["market_id"] == "hyperliquid:SOL-PERP"
        assert "execution_score" in body[0]
        assert isinstance(body[0]["warnings"], list)
    finally:
        app.dependency_overrides.clear()
