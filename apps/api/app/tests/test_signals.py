"""Signal-correctness regression tests.

OI 'expansion' must reflect positioning (contracts), not price. A pure price move
with unchanged contracts should NOT register as OI growth.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import asyncio

import pytest
from sqlmodel import SQLModel, Session, create_engine, select

from app.collectors.base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot
from app.jobs import collect_snapshots as J
from app.models import Market, MarketSnapshot, MetricScore, Venue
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


def _snap(sym, price, vol, oi, funding, basis_idx):
    return NormalizedSnapshot(
        venue_slug="x", symbol=sym, mark_price=price, index_price=basis_idx,
        last_price=price, funding_rate=funding, funding_interval_hours=8.0,
        open_interest=oi, open_interest_usd=oi * price, volume_24h=vol,
        best_bid=price * 0.999, best_ask=price * 1.001,
    )


class _MixedAdapter(BasePerpAdapter):
    """One deep crypto market + two thin pre-IPO markets of differing activity."""

    venue_slug = "x"
    venue_name = "X"
    venue_type = "CEX"
    base_url = ""

    async def fetch_markets(self):
        return [
            NormalizedMarket("x", "BIG", "BIG", "USD", asset_class="crypto"),
            NormalizedMarket("x", "PHOT", "PHOT", "USD", asset_class="pre_ipo"),
            NormalizedMarket("x", "PCOLD", "PCOLD", "USD", asset_class="pre_ipo"),
        ]

    async def fetch_snapshots(self, markets, orderbook_top_n=0):
        return [
            _snap("BIG", 100.0, 5e9, 5e7, 0.00001, 100.0),   # huge crypto
            _snap("PHOT", 160.0, 5e6, 3e4, 0.0009, 158.0),   # active pre-IPO
            _snap("PCOLD", 70.0, 5e4, 1e2, 0.00001, 69.99),  # quiet pre-IPO
        ]


def test_pre_ipo_scored_within_its_own_class(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(J, "engine", engine)
    monkeypatch.setattr(J, "get_adapters", lambda slugs, client: [_MixedAdapter(client)])

    asyncio.run(J.collect_once())

    with Session(engine) as s:
        scores = {
            m.symbol: sc.interest_score
            for m in s.exec(select(Market)).all()
            for sc in [s.exec(
                select(MetricScore).where(MetricScore.market_id == m.id)
            ).first()]
            if sc
        }

    # The active pre-IPO market must out-rank the quiet one within their cohort,
    # and not be crushed toward zero by the far larger crypto market.
    assert scores["PHOT"] > scores["PCOLD"]
    assert scores["PHOT"] > 50


def test_writes_are_batched_not_per_market(monkeypatch):
    from sqlalchemy import event

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(J, "engine", engine)
    monkeypatch.setattr(J, "get_adapters", lambda slugs, client: [_MixedAdapter(client)])

    commits = {"n": 0}
    event.listen(engine, "commit", lambda conn: commits.__setitem__("n", commits["n"] + 1))

    result = asyncio.run(J.collect_once())

    # All 3 markets persisted, but commits stay O(venues), not O(markets):
    # one venue persist + scoring, not one-per-market.
    assert result["snapshots_written"] == 3
    assert commits["n"] <= 4, f"commits scaled with markets: {commits['n']}"


class _BookAdapter(BasePerpAdapter):
    """Includes top-of-book only on a full pass (orderbook_top_n is not None)."""

    venue_slug = "ob"
    venue_name = "OB"
    venue_type = "CEX"
    base_url = ""

    async def fetch_markets(self):
        return [NormalizedMarket("ob", "A", "A", "USD")]

    async def fetch_snapshots(self, markets, orderbook_top_n=0):
        s = NormalizedSnapshot(
            venue_slug="ob", symbol="A", mark_price=100.0, volume_24h=1e6,
            open_interest=10.0, open_interest_usd=1000.0,
        )
        if orderbook_top_n is not None:  # full pass fetches the book
            s.best_bid, s.best_ask = 99.9, 100.1
        return [s]


def test_fast_pass_skips_orderbook_writes(monkeypatch):
    from app.models import MarketSnapshot, OrderbookSnapshot

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(J, "engine", engine)
    monkeypatch.setattr(J, "get_adapters", lambda slugs, client: [_BookAdapter(client)])

    asyncio.run(J.collect_once(include_orderbook=False))  # fast pass
    with Session(engine) as s:
        assert len(s.exec(select(MarketSnapshot)).all()) == 1  # price still updated
        assert len(s.exec(select(OrderbookSnapshot)).all()) == 0  # no book row

    asyncio.run(J.collect_once(include_orderbook=True))  # full pass
    with Session(engine) as s:
        assert len(s.exec(select(OrderbookSnapshot)).all()) == 1  # book now written


class _ProxyFailAdapter(BasePerpAdapter):
    venue_slug = "vv"
    venue_name = "VV"
    venue_type = "CEX"
    base_url = ""

    async def fetch_markets(self):
        raise RuntimeError("407 Proxy Authentication Required")

    async def fetch_snapshots(self, markets, orderbook_top_n=0):
        raise RuntimeError("407 Proxy Authentication Required")


class _DirectOkAdapter(BasePerpAdapter):
    venue_slug = "vv"
    venue_name = "VV"
    venue_type = "CEX"
    base_url = ""

    async def fetch_markets(self):
        return [NormalizedMarket("vv", "Z", "Z", "USD")]

    async def fetch_snapshots(self, markets, orderbook_top_n=0):
        return [
            NormalizedSnapshot(
                venue_slug="vv", symbol="Z", mark_price=10.0, volume_24h=1e6,
                open_interest=5.0, open_interest_usd=50.0,
            )
        ]


def test_direct_fallback_recovers_when_proxy_fails(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(J, "engine", engine)
    monkeypatch.setattr(J, "_build_proxy_url", lambda: "http://proxy:9")  # proxy "configured"

    # First get_adapters call = proxied (fails 407); second = direct (works).
    seq = {"n": 0}

    def fake_get_adapters(slugs, client):
        seq["n"] += 1
        return [_ProxyFailAdapter(client)] if seq["n"] == 1 else [_DirectOkAdapter(client)]

    monkeypatch.setattr(J, "get_adapters", fake_get_adapters)

    result = asyncio.run(J.collect_once(include_orderbook=False))

    # The proxy failed but the direct fallback collected the venue anyway.
    assert result["venue_status"].get("vv", {}).get("ok") is True
    assert result["snapshots_written"] == 1

