"""Chart series must return the NEWEST snapshots, ascending in time.

Regression: the endpoints used ORDER BY timestamp ASC LIMIT n, which returns the
OLDEST n rows. Once a market had more than n snapshots the charts froze on
ancient history and every recent timeframe looked empty.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import SQLModel, Session, create_engine

from app.api.routes_markets import market_series
from app.models import Market, MarketSnapshot, Venue


def _seed(n: int) -> tuple[object, int]:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with Session(engine) as s:
        v = Venue(name="V", slug="v", type="CEX")
        s.add(v)
        s.commit()
        s.refresh(v)
        m = Market(venue_id=v.id, symbol="BTC", base_asset="BTC", quote_asset="USD")
        s.add(m)
        s.commit()
        s.refresh(m)
        for i in range(n):
            # price encodes the index so we can assert which rows came back.
            s.add(MarketSnapshot(market_id=m.id, timestamp=base + timedelta(minutes=i), mark_price=float(i)))
        s.commit()
        mid = m.id
    return engine, mid


def test_series_returns_newest_limited_ascending():
    engine, mid = _seed(10)
    with Session(engine) as s:
        rows = market_series(s, mid, limit=3)
    # The 3 NEWEST snapshots (indices 7,8,9), returned oldest-first for plotting.
    assert [r.mark_price for r in rows] == [7.0, 8.0, 9.0]


def test_series_under_limit_returns_all_ascending():
    engine, mid = _seed(4)
    with Session(engine) as s:
        rows = market_series(s, mid, limit=500)
    assert [r.mark_price for r in rows] == [0.0, 1.0, 2.0, 3.0]
