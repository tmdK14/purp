"""Trust guard regression tests for the collection job.

The cardinal rule: purp must NEVER persist or serve fabricated prices to traders.
A venue that returns no live data is skipped (reported degraded), not faked —
unless synthetic fallback is explicitly enabled for local development.
"""
from __future__ import annotations

import asyncio

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select

from app import config
from app.collectors.base import BasePerpAdapter
from app.jobs import collect_snapshots as J
from app.models import MarketSnapshot


class _BrokenAdapter(BasePerpAdapter):
    venue_slug = "broken"
    venue_name = "Broken"
    venue_type = "CEX"
    base_url = ""

    async def fetch_markets(self):
        raise RuntimeError("boom")

    async def fetch_snapshots(self, markets, orderbook_top_n=0):
        raise RuntimeError("boom")


@pytest.fixture
def isolated_db(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(J, "engine", engine)
    monkeypatch.setattr(J, "get_adapters", lambda slugs, client: [_BrokenAdapter(client)])
    return engine


def _snapshot_count(engine) -> int:
    with Session(engine) as s:
        return len(s.exec(select(MarketSnapshot)).all())


def test_failed_venue_persists_no_mock_data(isolated_db, monkeypatch):
    monkeypatch.setattr(config.settings, "allow_mock_fallback", False)
    result = asyncio.run(J.collect_once())

    assert result["snapshots_written"] == 0
    assert _snapshot_count(isolated_db) == 0, "fabricated data must never be persisted"
    assert result["venue_status"]["broken"]["ok"] is False


def test_mock_only_when_explicitly_enabled(isolated_db, monkeypatch):
    monkeypatch.setattr(config.settings, "allow_mock_fallback", True)
    result = asyncio.run(J.collect_once())

    # Dev-only escape hatch: synthetic data is allowed solely when opted in.
    assert result["snapshots_written"] > 0
    assert result["venue_status"]["broken"]["mock"] is True
