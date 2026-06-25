"""End-to-end test for POST /markets/{id}/order-preview over a seeded DB."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.database import get_session
from app.main import app
from app.models import (
    Market,
    MarketSnapshot,
    MetricScore,
    OrderbookSnapshot,
    Venue,
)
from app.services import queries


def _client() -> TestClient:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,  # one shared in-memory DB across connections
    )
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)

    with Session(engine) as s:
        v = Venue(name="Hyperliquid", slug="hyperliquid", type="DEX")
        s.add(v)
        s.commit()
        s.refresh(v)
        m = Market(venue_id=v.id, symbol="SOL-PERP", base_asset="SOL", quote_asset="USD")
        s.add(m)
        s.commit()
        s.refresh(m)
        s.add(MarketSnapshot(
            market_id=m.id, timestamp=now, mark_price=100.0, last_price=100.0,
            open_interest=1e6, open_interest_usd=1e8, volume_24h=1e9,
            funding_rate=0.0001, funding_interval_hours=8.0,
        ))
        s.add(OrderbookSnapshot(
            market_id=m.id, timestamp=now, spread_bps=2.0,
            depth_10bps_bid=1e6, depth_10bps_ask=1e6,
            depth_50bps_bid=5e6, depth_50bps_ask=5e6,
        ))
        s.add(MetricScore(
            market_id=m.id, timestamp=now, quality_score=80.0, interest_score=70.0,
            risk_score=50.0, liquidity_score=85.0,
        ))
        s.commit()

    def _override():
        with Session(engine) as s:
            queries.refresh_rows_cache(s)  # warm cache from this engine
            yield s

    app.dependency_overrides[get_session] = _override
    return TestClient(app)


def test_order_preview_endpoint_returns_estimate():
    client = _client()
    try:
        resp = client.post(
            "/markets/hyperliquid:SOL-PERP/order-preview",
            json={"side": "long", "size_usd": 10_000, "leverage": 5},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["notional_usd"] == 10_000
        assert body["margin_required_usd"] == 2_000
        assert body["base_size"] == 100.0
        assert body["slippage"]["slippage_bps"] is not None
        assert body["liquidation"]["distance_pct"] == 20.0
        assert body["is_deep_link"] is True
    finally:
        app.dependency_overrides.clear()


def test_order_preview_invalid_input_is_400():
    client = _client()
    try:
        resp = client.post(
            "/markets/hyperliquid:SOL-PERP/order-preview",
            json={"side": "long"},  # no size
        )
        assert resp.status_code == 400
    finally:
        app.dependency_overrides.clear()
