"""Delisted markets get deactivated; relistings reactivate them."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import SQLModel, Session, create_engine, select

from app.models import Market, MarketSnapshot, Venue
from app.services.queries import deactivate_stale_markets


def _engine():
    e = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(e)
    return e


def _market(s: Session, venue_id: int, symbol: str, age_hours: float) -> int:
    m = Market(venue_id=venue_id, symbol=symbol, base_asset=symbol, quote_asset="USD")
    s.add(m)
    s.commit()
    s.refresh(m)
    s.add(MarketSnapshot(
        market_id=m.id,
        timestamp=datetime.now(timezone.utc) - timedelta(hours=age_hours),
        mark_price=1.0,
    ))
    s.commit()
    return m.id


def test_deactivates_only_stale_markets():
    e = _engine()
    with Session(e) as s:
        v = Venue(name="V", slug="v", type="CEX")
        s.add(v)
        s.commit()
        s.refresh(v)
        fresh = _market(s, v.id, "FRESH", age_hours=0.1)
        stale = _market(s, v.id, "STALE", age_hours=30)

        n = deactivate_stale_markets(s, older_than_seconds=24 * 3600)
        assert n == 1
        assert s.get(Market, stale).is_active is False
        assert s.get(Market, fresh).is_active is True


def test_disabled_when_threshold_zero():
    e = _engine()
    with Session(e) as s:
        v = Venue(name="V", slug="v", type="CEX")
        s.add(v)
        s.commit()
        s.refresh(v)
        _market(s, v.id, "OLD", age_hours=100)
        assert deactivate_stale_markets(s, older_than_seconds=0) == 0
        assert s.exec(select(Market).where(Market.symbol == "OLD")).first().is_active is True
