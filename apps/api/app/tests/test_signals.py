"""Signal-correctness regression tests.

OI 'expansion' must reflect positioning (contracts), not price. A pure price move
with unchanged contracts should NOT register as OI growth.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import SQLModel, Session, create_engine

from app.models import Market, MarketSnapshot, Venue
from app.services.queries import build_rows


def test_oi_change_is_price_independent():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)

    with Session(engine) as s:
        v = Venue(name="V", slug="v", type="CEX")
        s.add(v)
        s.commit()
        s.refresh(v)
        m = Market(venue_id=v.id, symbol="BTC", base_asset="BTC", quote_asset="USD")
        s.add(m)
        s.commit()
        s.refresh(m)

        # Previous: price 90, 100 contracts -> $9,000 notional.
        s.add(
            MarketSnapshot(
                market_id=m.id, timestamp=now - timedelta(minutes=5),
                mark_price=90.0, open_interest=100.0, open_interest_usd=9000.0,
            )
        )
        # Latest: price 110 (+22%), STILL 100 contracts -> $11,000 notional.
        s.add(
            MarketSnapshot(
                market_id=m.id, timestamp=now,
                mark_price=110.0, open_interest=100.0, open_interest_usd=11000.0,
            )
        )
        s.commit()

        row = next(r for r in build_rows(s) if r["symbol"] == "BTC")

    # Contracts unchanged -> ~0% OI change, despite a +22% notional swing.
    assert abs(row["oi_change_pct"]) < 1e-6
