import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.models import PaperVault, PaperVaultSnapshot, StrategyListing, WalletCohort
from app.services import vault_candles


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


def _listing(session, coin="BTC"):
    cohort = WalletCohort(slug="top", name="Top")
    session.add(cohort)
    session.commit()
    session.refresh(cohort)
    vault = PaperVault(slug=coin.lower(), name=coin, coin=coin, cohort_id=cohort.id)
    session.add(vault)
    session.commit()
    session.refresh(vault)
    listing = StrategyListing(slug=coin.lower(), name=coin, paper_vault_id=vault.id)
    session.add(listing)
    session.commit()
    session.refresh(listing)
    return vault, listing


def test_falls_back_to_snapshot_prices_when_the_venue_has_no_candles(monkeypatch):
    async def _no_candles(self, coin, interval, start_ms, end_ms):
        return []  # coin not listed on Hyperliquid

    monkeypatch.setattr(vault_candles.HyperliquidAdapter, "fetch_candles", _no_candles)
    with Session(_engine()) as session:
        vault, listing = _listing(session, "MRVL")
        now = datetime.now(timezone.utc)
        for i in range(3):
            session.add(PaperVaultSnapshot(
                vault_id=vault.id, timestamp=now - timedelta(hours=3 - i), price=40.0 + i,
                raw_verdict=0.0, target_allocation=0.0, effective_voices=0.0, contributing_wallets=0,
            ))
        session.commit()
        result = asyncio.run(vault_candles.strategy_candles(session, listing, days=7))
    assert result["source"] == "snapshot"
    assert [c["close"] for c in result["candles"]] == [40.0, 41.0, 42.0]
    assert result["candles"][0]["open"] == result["candles"][0]["close"]  # flat OHLC


def test_a_venue_error_degrades_to_snapshot_rather_than_failing(monkeypatch):
    async def _boom(self, coin, interval, start_ms, end_ms):
        raise RuntimeError("venue 500")

    monkeypatch.setattr(vault_candles.HyperliquidAdapter, "fetch_candles", _boom)
    with Session(_engine()) as session:
        vault, listing = _listing(session, "ZHIPU")
        session.add(PaperVaultSnapshot(
            vault_id=vault.id, timestamp=datetime.now(timezone.utc), price=12.5,
            raw_verdict=0.0, target_allocation=0.0, effective_voices=0.0, contributing_wallets=0,
        ))
        session.commit()
        result = asyncio.run(vault_candles.strategy_candles(session, listing, days=7))
    assert result["source"] == "snapshot"
    assert result["candles"][0]["close"] == 12.5


def test_real_candles_are_used_when_the_venue_returns_them(monkeypatch):
    ts = datetime.now(timezone.utc)

    async def _candles(self, coin, interval, start_ms, end_ms):
        return [{"timestamp": ts, "open": 100.0, "high": 110.0, "low": 95.0, "close": 105.0}]

    monkeypatch.setattr(vault_candles.HyperliquidAdapter, "fetch_candles", _candles)
    with Session(_engine()) as session:
        _vault, listing = _listing(session, "BTC")
        # Cache is keyed by (coin, interval, days); a fresh coin avoids cross-test bleed.
        result = asyncio.run(vault_candles.strategy_candles(session, listing, days=3))
    assert result["source"] == "hyperliquid"
    assert result["candles"][0]["high"] == 110.0
