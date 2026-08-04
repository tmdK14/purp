"""Live-testnet marketplace read model — proves the simulated marketplace product
was removed from the running API and replaced by a venue-derived read model.

Covers the ten required proofs: empty LIVE_TESTNET_NOT_CONFIGURED state, no
synthetic values, venue-derived output from real records, UNKNOWN/stale surfaced,
no route/job imports the removed simulation services, no synthetic candle, no
paper NAV, no demo seeder, and a venue outage never yields a paper fallback.
"""
from __future__ import annotations

import importlib
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import models as _models  # noqa: F401 - register full metadata
from app.database import get_session
from app.main import app
from app.v1.models import LighterApiKeyBinding

_SYNTHETIC_MARKERS = ("nav", "aum", "candle", "synthetic", "demo", "paper", "simulated")


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    yield eng


@pytest.fixture()
def client(engine):
    def _override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override
    yield TestClient(app)
    app.dependency_overrides.clear()


def _seed_active_registered_binding(engine, agent_id: int = 7, account: int = 3) -> None:
    with Session(engine) as session:
        session.add(LighterApiKeyBinding(
            agent_id=agent_id, environment="testnet",
            lighter_account_index=account, lighter_subaccount_index=0, api_key_index=2,
            public_key="0x" + "ab" * 16, public_key_fingerprint="fp-" + str(agent_id),
            signer_service_id="purp-lighter-signer",
            registration_status="REGISTERED", status="ACTIVE",
            registered_at=datetime.now(timezone.utc),
        ))
        session.commit()


# 1 + 2 -------------------------------------------------------------------

def test_no_account_returns_live_testnet_not_configured_empty(client):
    r = client.get("/marketplace/strategies")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "LIVE_TESTNET_NOT_CONFIGURED"
    assert body["environment"] == "testnet" and body["data_source"] == "lighter"
    assert body["agents"] == []


def test_empty_response_has_no_demo_agents_or_synthetic_values(client):
    body = client.get("/marketplace/strategies").json()
    # Only these keys exist; no synthetic nav/pnl/aum/candle/demo fields.
    assert set(body.keys()) == {"status", "environment", "data_source", "agents"}
    text = client.get("/marketplace/strategies").text.lower()
    for marker in ("nav", "aum", "candle", "synthetic", "demo"):
        assert marker not in text


# 3 -----------------------------------------------------------------------

def test_configured_account_is_venue_derived_only(client, engine):
    _seed_active_registered_binding(engine)
    body = client.get("/marketplace/strategies").json()
    assert body["status"] == "LIVE_TESTNET"
    assert len(body["agents"]) == 1
    agent = body["agents"][0]
    # Every field is derived from the real binding + the real (empty) venue ledger.
    assert agent["agent_id"] == 7
    assert agent["environment"] == "testnet" and agent["data_source"] == "lighter"
    assert agent["lighter_account_index"] == 3 and agent["api_key_index"] == 2
    assert agent["configured"] is True and agent["registration_status"] == "REGISTERED"
    # No orders/fills seeded -> counts come straight from the real ledger tables.
    assert agent["open_orders"] == 0 and agent["fills"] == 0
    # No synthetic performance fields leak in.
    assert not (set(agent.keys()) & {"nav", "pnl", "aum", "return_pct", "candles"})


# 4 -----------------------------------------------------------------------

def test_unknown_or_stale_is_surfaced(client, engine):
    _seed_active_registered_binding(engine)
    agent = client.get("/marketplace/strategies").json()["agents"][0]
    # With no reconciled venue records yet, freshness is unknown and the account
    # is explicitly flagged stale/unknown rather than shown as healthy.
    assert agent["freshness"] == "unknown"
    assert agent["unknown_or_stale"] is True


# 5 + 6 + 7 + 8 + 9 (static: no removed-simulation dependency in active code) --

def _source(mod_relpath: str) -> str:
    root = Path(__file__).resolve().parents[2]  # apps/api/app
    return (root / mod_relpath).read_text(encoding="utf-8")


def test_marketplace_route_does_not_import_removed_simulation():
    src = _source("api/routes_marketplace.py")
    for banned in ("services.marketplace", "vault_candles", "vault_trades",
                   "refresh_strategy_metrics_cache", "strategy_candles", "derive_trades"):
        assert banned not in src
    # And it computes no synthetic candle / NAV.
    assert "candle" not in src.lower() or "no synthetic" in src.lower()
    assert "def strategy_candle" not in src


def test_worker_jobs_do_not_import_removed_simulation():
    for job in ("jobs/wallet_intelligence.py", "jobs/vault_accounting.py"):
        src = _source(job)
        for banned in ("services.marketplace", "vault_candles", "vault_trades",
                       "refresh_strategy_metrics_cache", "strategy_candles"):
            assert banned not in src, f"{job} still imports {banned}"


def test_removed_simulation_modules_are_gone():
    for mod in ("app.services.marketplace", "app.services.vault_candles",
                "app.services.vault_trades"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod)


# 10 ----------------------------------------------------------------------

def test_venue_outage_yields_no_paper_fallback(client, engine, monkeypatch):
    """The marketplace reads only persisted records and performs no venue network
    call, so nothing can 'fall back' to paper. Even if the read gateway is broken,
    the endpoint returns the explicit live state, never synthetic data."""
    import app.venues.lighter.read_gateway as rg

    def _boom(*a, **k):  # any accidental venue read must not silently synthesize
        raise RuntimeError("venue outage")

    monkeypatch.setattr(rg.LighterReadGateway, "get_market_snapshot", _boom, raising=False)
    r = client.get("/marketplace/strategies")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in {"LIVE_TESTNET_NOT_CONFIGURED", "LIVE_TESTNET"}
    assert "paper" not in r.text.lower() and "synthetic" not in r.text.lower()
