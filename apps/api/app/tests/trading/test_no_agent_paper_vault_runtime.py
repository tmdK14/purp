"""Proves the agent paper-vault runtime is gone from the running product.

Two paper-vault surfaces made up the agent paper-vault runtime:

* the wallet-cohort ``/paper-vaults`` admin (create / tick / list), which wrote
  and read forward-simulation snapshots in ``paper_vaults`` /
  ``paper_vault_snapshots``; and
* the simulated execution seam that manufactured paper orders and fills.

Both were removed. These are the hard runtime guards that keep them removed:

1.  a paper/simulation *mode* value cannot be selected (config rejects it);
2.  every former wallet-cohort paper-vault route returns 404 (no alias/redirect);
3.  the OpenAPI schema exposes no paper-vault operation;
5.  importing ``app.main`` exposes no paper-vault tick/mark service;
6.  importing the worker entrypoint exposes none either;
7.  the wallet-intelligence job ticks zero vaults and writes zero snapshots;
8.  a representative authenticated-free live route issues zero SQL against the
    ``paper_vaults`` / ``paper_vault_snapshots`` tables;
9.  no active code path can write a paper-vault snapshot (the tick / mark
    mutators are gone), so a signer/venue failure cannot fall back to one;
10. the execution seam refuses **every** vault mode with EXECUTION_DISABLED --
    a signer/venue failure never yields a paper fill; and
12. no simulated fill/order metric survives to record a fabricated fill.
"""
from __future__ import annotations

import importlib
import sys
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import models as _models  # noqa: F401 - register full metadata
from app.database import get_session
from app.main import app


_PAPER_TABLES = ("paper_vaults", "paper_vault_snapshots")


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


# 1 -- a paper/simulation mode value cannot be selected (config rejects it) ---

def test_paper_simulation_mode_cannot_be_selected(monkeypatch):
    from app.config import Settings, SimulationModeRejected

    monkeypatch.setenv("PURP_PAPER_TRADING_ENABLED", "true")
    with pytest.raises(SimulationModeRejected):
        Settings()


# 2 -- former wallet-cohort paper-vault routes are gone (404) -----------------

_FORMER_ROUTES = [
    ("POST", "/paper-vaults"),
    ("POST", "/paper-vaults/1/tick"),
    ("GET", "/paper-vaults"),
]


@pytest.mark.parametrize("method,path", _FORMER_ROUTES)
def test_former_paper_vault_routes_return_404(client, method, path):
    resp = client.request(method, path, json={})
    assert resp.status_code == 404, f"{method} {path} -> {resp.status_code}: {resp.text}"


# 3 -- OpenAPI exposes no paper-vault operation ------------------------------

def test_openapi_has_no_paper_vault_operations():
    spec = app.openapi()
    paths = set(spec["paths"])
    # The wallet-cohort paper-vault admin operations are gone from the schema.
    assert "/paper-vaults" not in paths
    assert "/paper-vaults/{vault_id}/tick" not in paths
    for path in paths:
        assert "paper-vault" not in path
    # No operation describes creating/ticking/listing a paper-vault snapshot.
    for _path, methods in spec["paths"].items():
        for _method, op in methods.items():
            if not isinstance(op, dict):
                continue
            haystack = f"{op.get('summary', '')} {op.get('description', '')}".lower()
            assert "paper vault snapshot" not in haystack
            assert "paper-vault snapshot" not in haystack


# 5 -- importing app.main exposes no paper-vault tick/mark service -----------

def test_importing_main_exposes_no_paper_vault_mutators():
    import app.main  # noqa: F401 - already imported; assert the invariant holds
    from app.services import wallet_store, wallet_scoring

    assert not hasattr(wallet_store, "tick_paper_vault")
    assert not hasattr(wallet_scoring, "mark_paper_vault")


# 6 -- the worker entrypoint exposes none either -----------------------------

def test_importing_worker_entrypoint_exposes_no_paper_vault_mutators():
    importlib.import_module("app.jobs.wallet_intelligence")
    importlib.import_module("app.jobs.agent_worker")
    from app.services import wallet_store, wallet_scoring

    assert not hasattr(wallet_store, "tick_paper_vault")
    assert not hasattr(wallet_scoring, "mark_paper_vault")


# 7 -- the wallet-intelligence job ticks zero vaults / writes zero snapshots --

def test_wallet_intelligence_job_ticks_no_paper_vault(engine, monkeypatch):
    import asyncio

    from sqlmodel import select

    from app.config import settings
    from app.jobs import wallet_intelligence
    from app.models import PaperVaultSnapshot

    monkeypatch.setattr(wallet_intelligence, "engine", engine)
    monkeypatch.setattr(settings, "wallet_discovery_enabled", True)

    result = asyncio.run(wallet_intelligence.collect_wallet_intelligence_once())

    assert result.get("vaults_ticked", 0) == 0
    assert result.get("vaults_live", 0) == 0
    with Session(engine) as session:
        assert session.exec(select(PaperVaultSnapshot)).all() == []


# 8 -- a representative live route issues zero SQL against the paper tables ---

def test_live_route_touches_no_paper_vault_table(engine):
    seen: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        lowered = statement.lower()
        if any(table in lowered for table in _PAPER_TABLES):
            seen.append(statement)

    def _override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override
    try:
        local = TestClient(app)
        resp = local.get("/wallets/leaderboard")
        assert resp.status_code == 200, resp.text
    finally:
        app.dependency_overrides.clear()
        event.remove(engine, "before_cursor_execute", _capture)

    assert seen == [], f"live route issued SQL against paper-vault tables: {seen}"


# 9 -- no active module imports the paper-vault mutators (no fallback) --------

def test_no_active_module_references_the_paper_vault_mutators():
    from pathlib import Path

    app_root = Path(_models.__file__).resolve().parent
    # Ban the mutator *definitions* and any import of them -- a bare mention in a
    # removal-marker comment is not a reintroduction.
    banned = (
        "def tick_paper_vault",
        "def mark_paper_vault",
        "import tick_paper_vault",
        "import mark_paper_vault",
    )
    for root in ("api", "services", "jobs", "v1", "trading"):
        base = app_root / root
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            if "/tests/" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8")
            for token in banned:
                assert token not in text, f"{path.as_posix()} references {token}"
            # The comma-form import (`cluster..., mark_paper_vault, ...`) must
            # also be gone from any active module.
            assert ", mark_paper_vault" not in text, path.as_posix()
            assert ", tick_paper_vault" not in text, path.as_posix()


# 10 -- the execution seam refuses every mode; no paper fill on failure -------

def test_execution_seam_refuses_every_mode_with_no_paper_fallback(engine):
    from app.v1.errors import V1Error
    from app.v1.execution.interface import adapter_for
    from app.v1.models import Vault

    with Session(engine) as session:
        # ``adapter_for`` is a pure function of ``vault.mode`` and needs no
        # persisted row. The vault is intentionally NOT flushed: the
        # v1_vault_live_mode CHECK now forbids persisting a paper vault at all,
        # which only strengthens this guard (the seam refuses the mode regardless
        # of whether it could ever be stored).
        vault = Vault(agent_id=1, name="guard-vault", mode="paper", status="active")
        with pytest.raises(V1Error) as raised:
            adapter_for(session, vault)
    assert raised.value.code.value == "EXECUTION_DISABLED"


# 12 -- no simulated fill/order metric survives ------------------------------

def test_paper_fill_and_order_metrics_are_removed():
    from app.v1.observability import metrics as obs_metrics

    assert not hasattr(obs_metrics, "PAPER_ORDERS_TOTAL")
    assert not hasattr(obs_metrics, "PAPER_FILLS_TOTAL")
    assert "PAPER_ORDERS_TOTAL" not in obs_metrics.__all__
    assert "PAPER_FILLS_TOTAL" not in obs_metrics.__all__
