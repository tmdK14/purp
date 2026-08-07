"""Plan 1 Task 5D: the paper/shadow estate is archived read-only.

These tests pin the archival guarantee from both ends:

* the ORM archival guard refuses every write (insert / update / delete) of a
  paper model, so no application code path can mutate the frozen estate; and
* the consumer surface (marketplace, vault creation, paper deposits/withdrawals)
  refuses or omits the archived data, and the wallet-intelligence job no longer
  ticks vaults or writes snapshots.

The *archival seam*: the guard is a SQLAlchemy ``before_flush`` listener, so it
only sees ORM unit-of-work writes -- which is exactly how application services
mutate rows. A pre-existing row is therefore seeded here with a Core
``insert()`` executed on the connection, which the flush guard never observes,
mirroring rows written before the freeze.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, insert as sa_insert
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from fastapi.testclient import TestClient

from app.config import settings
from app.database import get_session
from app.models import (
    PaperVault, PaperVaultSnapshot, StrategyListing, StrategyAgent, UserSession,
)
from app.services.auth import _hash
from app.trading.models.immutability import ARCHIVED_MODELS, ArchivedRecordError
from app.v1.models import User


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return engine


def _seed_paper_vault(engine, *, slug="btc-smart-money", coin="BTC") -> int:
    """Insert a paper vault via Core, bypassing the ORM archival flush guard."""
    with Session(engine) as session:
        result = session.execute(
            sa_insert(PaperVault.__table__).values(
                slug=slug, name=f"{coin} Smart Money", coin=coin, cohort_id=1,
            )
        )
        session.commit()
        return int(result.inserted_primary_key[0])


def _seed_snapshot(engine, vault_id: int) -> None:
    with Session(engine) as session:
        start = datetime.now(timezone.utc) - timedelta(days=5)
        session.execute(
            sa_insert(PaperVaultSnapshot.__table__).values(
                vault_id=vault_id, timestamp=start, price=100.0, raw_verdict=0.5,
                target_allocation=0.5, effective_voices=4.0, contributing_wallets=5,
                nav=100.0, hold_nav=100.0, turnover=0.5,
            )
        )
        session.commit()


# --------------------------------------------------------------------------- #
# Registry
# --------------------------------------------------------------------------- #

def test_archived_registry_covers_the_paper_estate():
    names = {model.__name__ for model in ARCHIVED_MODELS}
    # The paper-balance investor estate (PaperBalance / PaperBalanceEntry) was
    # removed from the running product and relocated to migration-only legacy
    # models, so it is no longer part of the ORM archival guard. The paper/shadow
    # marketplace vault estate remains archived read-only.
    assert names == {"PaperVault", "PaperVaultSnapshot"}


# --------------------------------------------------------------------------- #
# ORM guard: insert / update / delete are refused
# --------------------------------------------------------------------------- #

def test_orm_insert_of_paper_vault_snapshot_is_refused():
    engine = _engine()
    with Session(engine) as session:
        session.add(
            PaperVaultSnapshot(
                vault_id=1, timestamp=datetime.now(timezone.utc), price=1.0,
                raw_verdict=0.0, target_allocation=0.0, effective_voices=0.0,
                contributing_wallets=0,
            )
        )
        with pytest.raises(ArchivedRecordError):
            session.flush()


def test_orm_update_of_seeded_paper_vault_is_refused():
    engine = _engine()
    _seed_paper_vault(engine)
    with Session(engine) as session:
        vault = session.exec(select(PaperVault)).one()
        vault.name = "Renamed After Freeze"
        with pytest.raises(ArchivedRecordError):
            session.flush()


def test_orm_delete_of_seeded_paper_vault_is_refused():
    engine = _engine()
    _seed_paper_vault(engine)
    with Session(engine) as session:
        vault = session.exec(select(PaperVault)).one()
        session.delete(vault)
        with pytest.raises(ArchivedRecordError):
            session.flush()


def test_reads_of_archived_rows_remain_allowed():
    engine = _engine()
    vault_id = _seed_paper_vault(engine)
    with Session(engine) as session:
        vault = session.get(PaperVault, vault_id)
        assert vault is not None
        assert vault.coin == "BTC"


# --------------------------------------------------------------------------- #
# Consumer surface: marketplace, vault creation
# --------------------------------------------------------------------------- #

def _client(engine) -> TestClient:
    # Imported lazily: ``app.main`` wires the whole FastAPI app, so any unrelated
    # in-flight breakage there (e.g. paper-execution removal landing separately)
    # should not stop the ORM-guard and job tests in this module from running.
    from app.main import app

    def override():
        with Session(engine) as inner:
            yield inner

    app.dependency_overrides[get_session] = override
    return TestClient(app)


def _clear_overrides() -> None:
    from app.main import app

    app.dependency_overrides.clear()


def test_marketplace_is_live_testnet_and_never_surfaces_paper():
    """The marketplace is now a live-testnet read model: a paper listing in the DB
    is NEVER surfaced, and with no configured Lighter testnet account the endpoint
    returns the explicit empty LIVE_TESTNET_NOT_CONFIGURED state (no synthetic
    data, no paper fallback)."""
    engine = _engine()
    vault_id = _seed_paper_vault(engine)
    _seed_snapshot(engine, vault_id)
    with Session(engine) as session:
        listing = StrategyListing(
            slug="btc-smart-money", name="BTC Smart Money",
            paper_vault_id=vault_id, status="paper",
        )
        session.add(listing)
        session.commit()
        session.refresh(listing)
        listing_id = listing.id

    client = _client(engine)
    try:
        listed = client.get("/marketplace/strategies")
        assert listed.status_code == 200
        body = listed.json()
        # Explicit empty live-testnet state -- no configured account, no agents.
        assert body["status"] == "LIVE_TESTNET_NOT_CONFIGURED"
        assert body["environment"] == "testnet" and body["data_source"] == "lighter"
        assert body["agents"] == []
        # The paper listing never leaks into the response, in any field.
        assert "btc-smart-money" not in listed.text
        assert "paper" not in listed.text.lower()

        # The paper listing id is not a live account; the simulated detail/candles
        # endpoints were removed entirely.
        assert client.get(f"/marketplace/strategies/{listing_id}").status_code == 404
        assert (
            client.get(f"/marketplace/strategies/{listing_id}/detail").status_code
            == 404
        )
        assert (
            client.get(f"/marketplace/strategies/{listing_id}/candles").status_code
            == 404
        )
    finally:
        _clear_overrides()


def test_new_strategy_listing_creation_is_refused():
    engine = _engine()
    vault_id = _seed_paper_vault(engine)
    monkey_token = "archival-admin-token"
    prev = settings.admin_token
    settings.admin_token = monkey_token
    client = _client(engine)
    try:
        response = client.post(
            "/marketplace/strategies",
            headers={"x-admin-token": monkey_token},
            json={"slug": "new-listing", "name": "New", "paper_vault_id": vault_id},
        )
        # Paper strategy-listing creation was removed with the simulated
        # marketplace; the route no longer accepts POST (read-only live model).
        assert response.status_code in (404, 405)
    finally:
        settings.admin_token = prev
        _clear_overrides()


_OWNER = "0x" + "a1" * 20
_TOKEN = "archival-vault-token"


def _seed_owner_and_agent(engine) -> int:
    with Session(engine) as session:
        session.add(User(wallet_address=_OWNER))
        session.add(
            UserSession(
                address=_OWNER,
                token_hash=_hash(_TOKEN),
                scopes="account:read,account:trade",
                expires_at=datetime.now(timezone.utc) + timedelta(days=365),
            )
        )
        agent = StrategyAgent(
            owner_address=_OWNER, owner_wallet_address=_OWNER,
            name="Archival Cat", slug="archival-cat", status="restricted_live",
        )
        session.add(agent)
        session.commit()
        session.refresh(agent)
        return agent.id


def test_vault_creation_endpoint_refuses():
    engine = _engine()
    agent_id = _seed_owner_and_agent(engine)
    import app.main as main_module

    main_module._mutation_windows.clear()
    client = _client(engine)
    try:
        response = client.post(
            f"/v1/agents/{agent_id}/vaults",
            headers={
                "Authorization": f"Bearer {_TOKEN}",
                "Idempotency-Key": "archival-create-1",
            },
            json={"name": "Nope Vault", "capacity": "1000"},
        )
        # The V1 paper-vault creation route was removed with the paper-mode
        # contract (v1_vault_live_mode): the path is unregistered -> 404.
        assert response.status_code == 404
    finally:
        _clear_overrides()


def test_paper_deposit_and_withdrawal_endpoints_are_removed():
    """The paper-balance investor deposit/withdrawal endpoints were removed with
    the paper-balance investor runtime: the routes no longer exist, so they
    return 404 (not a 409 archival refusal)."""
    engine = _engine()
    _seed_owner_and_agent(engine)  # seeds the investor's wallet session
    client = _client(engine)
    try:
        deposit = client.post(
            "/v1/vaults/1/deposits",
            headers={
                "Authorization": f"Bearer {_TOKEN}",
                "Idempotency-Key": "archival-deposit-1",
            },
            json={"amount": "100"},
        )
        assert deposit.status_code == 404

        withdrawal = client.post(
            "/v1/vaults/1/withdrawals",
            headers={
                "Authorization": f"Bearer {_TOKEN}",
                "Idempotency-Key": "archival-withdraw-1",
            },
            json={"withdraw_all": True},
        )
        assert withdrawal.status_code == 404
    finally:
        _clear_overrides()


# --------------------------------------------------------------------------- #
# Wallet-intelligence job no longer ticks vaults or writes snapshots
# --------------------------------------------------------------------------- #

def test_wallet_intelligence_job_does_not_tick_or_snapshot(monkeypatch):
    from app.jobs import wallet_intelligence

    engine = _engine()
    monkeypatch.setattr(wallet_intelligence, "engine", engine)
    # No dynamic discovery and no seeds: the job observes zero wallets and makes
    # no network calls, exercising the path that previously ended in a vault tick.
    monkeypatch.setattr(settings, "wallet_discovery_enabled", True)

    result = asyncio.run(wallet_intelligence.collect_wallet_intelligence_once())

    assert result["vaults_ticked"] == 0
    assert result["vaults_live"] == 0
    with Session(engine) as session:
        assert session.exec(select(PaperVaultSnapshot)).all() == []
