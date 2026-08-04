"""Proves the V1 paper-balance investor runtime is gone from the running product.

The paper-balance investor surface -- the ``/paper-balance`` read, the admin
``/paper-grants`` write, and the investor deposit / withdrawal / portfolio
endpoints, plus the ``paper_balances`` ledger service and its ORM models -- was
removed. These are the hard runtime guards that keep it removed:

1. every former paper-investor route returns 404 (no alias/redirect/fallback);
2. the OpenAPI schema exposes no paper-investor operation;
4. importing ``app.main`` never loads ``app.v1.vaults.paper_balances``;
5. importing the worker entrypoint never loads it either;
6. no scheduled/registered job grants, syncs, deposits, withdraws, or builds a
   paper portfolio;
7. a representative authenticated live route issues zero SQL against the
   ``paper_balances`` / ``paper_balance_entries`` tables;
8. no active code path can write a paper balance (the service module is gone
   and nothing imports its mutators), so a signer/venue failure cannot fall
   back to one;
9. a paper/simulation *mode* value cannot be selected (config rejects it); and
10. no fallback surface can synthesize a balance/deposit/withdrawal/portfolio
    (the request/response schemas are gone).
"""
from __future__ import annotations

import importlib
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app import models as _models  # noqa: F401 - register full metadata
from app.database import get_session
from app.main import app
from app.models import UserSession
from app.services.auth import _hash
from app.v1.models import User


_APP_ROOT = Path(__file__).resolve().parents[2]  # apps/api/app
_PAPER_SERVICE = "app.v1.vaults.paper_balances"
_WALLET = "0x" + "de" * 20
_TOKEN = "no-paper-investor-runtime-token"


@pytest.fixture()
def engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(eng)
    with Session(eng) as session:
        session.add(User(wallet_address=_WALLET))
        session.add(
            UserSession(
                address=_WALLET,
                token_hash=_hash(_TOKEN),
                scopes="account:read,account:trade",
                expires_at=datetime.now(timezone.utc) + timedelta(days=365),
            )
        )
        session.commit()
    yield eng


@pytest.fixture()
def client(engine):
    def _override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override
    yield TestClient(app)
    app.dependency_overrides.clear()


def _auth() -> dict:
    return {"Authorization": f"Bearer {_TOKEN}"}


# 1 -- former paper-investor routes are gone (404, never an alias/redirect) ---

_FORMER_ROUTES = [
    ("GET", "/paper-balance"),
    ("POST", "/v1/admin/paper-grants"),
    ("POST", "/v1/vaults/1/deposits"),
    ("POST", "/v1/vaults/1/deposit/quote"),
    ("POST", "/v1/vaults/1/withdrawals"),
    ("POST", "/v1/vaults/1/withdrawal/quote"),
    ("GET", "/v1/portfolio"),
    ("GET", "/v1/portfolio/activity"),
    ("GET", "/v1/portfolio/vaults/1"),
]


@pytest.mark.parametrize("method,path", _FORMER_ROUTES)
def test_former_paper_investor_routes_return_404(client, method, path):
    resp = client.request(
        method, path, headers={**_auth(), "Idempotency-Key": "guard-key-123456"}, json={}
    )
    assert resp.status_code == 404, f"{method} {path} -> {resp.status_code}: {resp.text}"


# 2 -- OpenAPI exposes no paper-investor operation ---------------------------

def test_openapi_has_no_paper_investor_operations():
    spec = app.openapi()
    paths = set(spec["paths"])
    assert "/paper-balance" not in paths
    assert "/v1/admin/paper-grants" not in paths
    assert "/v1/portfolio" not in paths
    assert "/v1/portfolio/activity" not in paths
    for path, methods in spec["paths"].items():
        for method, op in methods.items():
            if not isinstance(op, dict):
                continue
            # No investor deposit/withdrawal/portfolio operation survives.
            if path.startswith("/v1/vaults/") and (
                path.endswith("/deposits")
                or path.endswith("/withdrawals")
                or path.endswith("/deposit/quote")
                or path.endswith("/withdrawal/quote")
            ):
                pytest.fail(f"paper-investor operation still present: {method} {path}")
            haystack = f"{op.get('summary', '')} {op.get('description', '')}".lower()
            assert "paper deposit" not in haystack
            assert "paper withdrawal" not in haystack
            assert "paper usdc balance" not in haystack


# 4 -- importing app.main never loads the paper-balance service --------------

def test_importing_main_does_not_load_paper_balances_service():
    import app.main  # noqa: F401 - already imported; assert the invariant holds
    assert _PAPER_SERVICE not in sys.modules


# 5 -- the worker entrypoint never loads it either ---------------------------

def test_importing_worker_entrypoint_does_not_load_paper_balances_service():
    # ``app.jobs.agent_worker`` is the loop the worker process (start_worker.py)
    # runs; importing it must not drag in the removed paper-balance service.
    sys.modules.pop(_PAPER_SERVICE, None)
    importlib.import_module("app.jobs.agent_worker")
    assert _PAPER_SERVICE not in sys.modules


# 6 -- no scheduled/registered job touches the paper-investor domain ---------

def test_vault_accounting_cycle_registers_no_paper_investor_step(engine):
    from app.jobs.vault_accounting import run_vault_accounting_cycle

    with Session(engine) as session:
        report = run_vault_accounting_cycle(session, now=datetime(2026, 7, 24, tzinfo=timezone.utc))
    banned = ("deposit", "withdraw", "portfolio", "grant", "paper_balance")
    for key in report:
        assert not any(token in key.lower() for token in banned), key


def test_startup_and_worker_wire_no_paper_investor_loop():
    for rel in ("main.py", "../start_worker.py"):
        src = (_APP_ROOT / rel).read_text(encoding="utf-8").lower()
        for banned in (
            "paper_balances",
            "deposit_loop",
            "withdrawal_loop",
            "portfolio_loop",
            "paper_grant",
        ):
            assert banned not in src, f"{rel} references {banned}"


# 7 -- an authenticated live route issues zero SQL against the paper tables --

def test_authenticated_live_route_touches_no_paper_table(engine):
    seen: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        lowered = statement.lower()
        if "paper_balances" in lowered or "paper_balance_entries" in lowered:
            seen.append(statement)

    def _override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = _override
    try:
        local = TestClient(app)
        resp = local.get("/auth/me", headers=_auth())
        assert resp.status_code == 200, resp.text
    finally:
        app.dependency_overrides.clear()
        event.remove(engine, "before_cursor_execute", _capture)

    assert seen == [], f"authenticated route issued SQL against paper tables: {seen}"


# 8 -- no active code path can write a paper balance (no fallback on failure) --

def test_paper_balance_service_module_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(_PAPER_SERVICE)


def test_no_active_module_imports_the_paper_balance_mutators():
    # A signer/venue failure path could only "fall back" to a paper balance by
    # importing the removed ledger service/mutators; no active module does.
    banned = ("paper_balances", "import PaperBalance", "PaperBalanceEntry")
    for root in ("v1", "trading", "api", "jobs"):
        base = _APP_ROOT / root
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            if "/tests/" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8")
            for token in banned:
                assert token not in text, f"{path.as_posix()} references {token}"


# 9 -- a paper/simulation mode value cannot be selected (config rejects it) ---

def test_paper_simulation_mode_cannot_be_selected(monkeypatch):
    from app.config import Settings
    from app.config import SimulationModeRejected

    monkeypatch.setenv("PURP_PAPER_TRADING_ENABLED", "true")
    with pytest.raises(SimulationModeRejected):
        Settings()


# 10 -- no fallback surface can synthesize a paper balance/portfolio ---------

def test_removed_paper_investor_schemas_are_gone():
    import app.v1.schemas as schemas

    for name in (
        "PaperBalanceOut",
        "PaperGrantRequest",
        "PaperGrantOut",
        "DepositQuoteRequest",
        "DepositRequest",
        "WithdrawalRequest",
        "PortfolioOut",
        "PortfolioSummaryOut",
        "ActivityPageOut",
    ):
        assert not hasattr(schemas, name), f"removed schema still present: {name}"
