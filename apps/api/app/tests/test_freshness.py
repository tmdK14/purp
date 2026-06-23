"""Data-freshness regression tests.

A row must carry how old its data is and self-mark stale once a source stops
updating — so the UI never shows "Live" over data a degraded venue left behind.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import SQLModel, Session, create_engine

from app.models import Market, MarketSnapshot, Venue
from app.services.queries import build_rows


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    return engine


def _seed(session: Session, symbol: str, age_seconds: float) -> None:
    venue = Venue(name="Test", slug=f"t_{symbol}", type="CEX")
    session.add(venue)
    session.commit()
    session.refresh(venue)
    market = Market(venue_id=venue.id, symbol=symbol, base_asset=symbol, quote_asset="USD")
    session.add(market)
    session.commit()
    session.refresh(market)
    ts = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    session.add(MarketSnapshot(market_id=market.id, timestamp=ts, mark_price=100.0))
    session.commit()


def test_fresh_row_not_stale():
    engine = _engine()
    with Session(engine) as s:
        _seed(s, "FRESH", age_seconds=5)
        row = next(r for r in build_rows(s) if r["symbol"] == "FRESH")
    assert row["age_seconds"] is not None and row["age_seconds"] < 60
    assert row["stale"] is False


def test_old_row_marked_stale():
    engine = _engine()
    with Session(engine) as s:
        _seed(s, "OLD", age_seconds=3 * 3600)  # 3h old, well past the threshold
        row = next(r for r in build_rows(s) if r["symbol"] == "OLD")
    assert row["age_seconds"] is not None and row["age_seconds"] > 3000
    assert row["stale"] is True
