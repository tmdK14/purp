"""Phase 6 WS3 Task 4: event instrumentation at the countable sites.

Each test drives the real event site (a direct function/method call or a
`TestClient` request) and reads the Prometheus registry before/after to prove
the matching metric family incremented exactly there. A few tests also assert
that a failing operation still raises its original exception unmodified (the
instrumentation must never swallow or replace it) and that a success counter
only increments on the success path, never on the failure path.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.v1.observability import metrics as obs_metrics


def _sum_samples(metric, suffix: str, **labels) -> float:
    total = 0.0
    for family in metric.collect():
        for sample in family.samples:
            if not sample.name.endswith(suffix):
                continue
            if all(sample.labels.get(key) == value for key, value in labels.items()):
                total += sample.value
    return total


def _count(metric, **labels) -> float:
    return _sum_samples(metric, "_total", **labels)


@pytest.fixture(autouse=True)
def _reset_metrics_registry():
    """Isolation fix (WS3): `REGISTRY` is a module-level singleton shared by
    every metrics test file, so without an explicit reset, state observed by
    one test/file leaks into another and makes absolute/delta assertions
    order-dependent. Reset before every test in this file so it passes
    regardless of what ran before it in the same process."""
    obs_metrics.reset_metrics()
    yield


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as open_session:
        yield open_session


# --- Auth failures (services/auth.py) --------------------------------------


def test_require_principal_missing_header_increments_auth_failures_session(session):
    from app.services.auth import require_principal

    before = _count(obs_metrics.AUTH_FAILURES_TOTAL, kind="session")
    with pytest.raises(HTTPException) as raised:
        require_principal(authorization=None, session=session)
    assert raised.value.status_code == 401
    after = _count(obs_metrics.AUTH_FAILURES_TOTAL, kind="session")
    assert after == before + 1


def test_require_principal_invalid_token_still_raises_the_original_exception(session):
    """The instrumentation must not swallow or replace the original failure."""
    from app.services.auth import require_principal

    with pytest.raises(HTTPException) as raised:
        require_principal(authorization="Bearer not-a-real-token", session=session)
    assert raised.value.status_code == 401
    assert raised.value.detail == "invalid or expired session"


# --- Admin auth failures (v1/admin_auth.py) ---------------------------------


def test_require_admin_principal_neither_credential_increments_principal_type_none():
    from app.v1.admin_auth import require_admin_principal

    before = _count(obs_metrics.ADMIN_AUTH_FAILURES_TOTAL, principal_type="none")
    with pytest.raises(HTTPException) as raised:
        require_admin_principal(authorization=None, x_admin_token=None, session=None)
    assert raised.value.status_code == 401
    after = _count(obs_metrics.ADMIN_AUTH_FAILURES_TOTAL, principal_type="none")
    assert after == before + 1


def test_require_admin_principal_both_credentials_increments_principal_type_none():
    from app.v1.admin_auth import require_admin_principal

    before = _count(obs_metrics.ADMIN_AUTH_FAILURES_TOTAL, principal_type="none")
    with pytest.raises(HTTPException) as raised:
        require_admin_principal(
            authorization="Bearer whatever", x_admin_token="whatever", session=None
        )
    assert raised.value.status_code == 401
    after = _count(obs_metrics.ADMIN_AUTH_FAILURES_TOTAL, principal_type="none")
    assert after == before + 1


# --- Rate limit rejections ---------------------------------------------------


def test_runtime_rate_limiter_429_increments_rate_limit_rejections():
    from app.v1.errors import V1Error
    from app.v1.rate_limit import RuntimeRateLimiter

    limiter = RuntimeRateLimiter(redis_url="", require_redis=False)
    before = _count(obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL, scope="runtime_preauth")
    limiter.hit("preauth:1.2.3.4", limit=1, window_seconds=60)
    with pytest.raises(V1Error) as raised:
        limiter.hit("preauth:1.2.3.4", limit=1, window_seconds=60)
    assert raised.value.status_code == 429
    after = _count(obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL, scope="runtime_preauth")
    assert after == before + 1


def test_mutation_rate_limit_middleware_429_scopes_to_mutation():
    from fastapi.testclient import TestClient

    import app.main as main_module
    from app.config import settings
    from app.database import get_session
    from app.main import app

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    def override():
        with Session(engine) as inner:
            yield inner

    app.dependency_overrides[get_session] = override
    main_module._mutation_windows.clear()
    original_limit = settings.mutation_rate_limit_per_minute
    settings.mutation_rate_limit_per_minute = 1
    try:
        client = TestClient(app, raise_server_exceptions=False)
        body = {"address": "0x" + "1" * 40}
        first = client.post("/auth/nonce", json=body)
        assert first.status_code == 200
        before = _count(obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL, scope="mutation")
        second = client.post("/auth/nonce", json=body)
        assert second.status_code == 429
        after = _count(obs_metrics.RATE_LIMIT_REJECTIONS_TOTAL, scope="mutation")
        assert after == before + 1
        client.close()
    finally:
        settings.mutation_rate_limit_per_minute = original_limit
        app.dependency_overrides.clear()
        main_module._mutation_windows.clear()
        engine.dispose()


# --- Risk-engine intents (v1/risk/engine.py) --------------------------------


def _risk_limits(**over) -> "object":
    from app.v1.models import VaultRiskLimits

    defaults = dict(
        vault_id=1,
        max_leverage=Decimal("100"),
        max_position_notional=Decimal("0"),
        max_position_pct_nav=Decimal("0"),
        max_total_exposure_pct_nav=Decimal("0"),
        max_market_exposure_pct_nav=Decimal("0"),
        max_daily_loss_pct=Decimal("0"),
        max_drawdown_pct=Decimal("0"),
        max_order_notional=Decimal("0"),
        max_orders_per_minute=0,
        max_slippage_bps=0,
        minimum_liquidity=Decimal("0"),
        allowed_markets=["BTC-PERP"],
        allowed_order_types=[],
        cooldown_seconds=0,
        close_only=False,
    )
    defaults.update(over)
    return VaultRiskLimits(**defaults)


def _risk_state(**over) -> "object":
    from app.v1.models import VaultRiskState

    defaults = dict(
        vault_id=1,
        close_only=False,
        close_only_reason="",
        day_start_nav=Decimal("0"),
        peak_nav=Decimal("0"),
        last_intent_at=None,
        state_version=0,
    )
    defaults.update(over)
    return VaultRiskState(**defaults)


def _risk_book():
    from app.v1.execution.model import BookQuote

    return BookQuote(
        bid=Decimal("99.9"), ask=Decimal("100.1"), mark=Decimal("100"),
        recent_volume=Decimal("1000000"), synthetic=False,
    )


def _risk_context(now, **over):
    defaults = dict(
        principal=SimpleNamespace(scopes=frozenset({"orders:write"})),
        deployment=SimpleNamespace(status="running"),
        agent=SimpleNamespace(status="paper"),
        vault=SimpleNamespace(status="active"),
        limits=_risk_limits(),
        state=_risk_state(),
        nav=Decimal("10000"),
        cash_balance=Decimal("10000"),
        positions={},
        market=_risk_book(),
        market_freshness_seconds=5,
        market_is_stale=False,
        day_start_nav=Decimal("0"),
        peak_nav=Decimal("0"),
        recent_order_count=0,
        last_intent_at=None,
        now=now,
    )
    defaults.update(over)
    return SimpleNamespace(**defaults)


def _risk_plan(now, **over):
    from app.v1.risk.rules import IntentPlan

    defaults = dict(
        market="BTC-PERP", action="open", side="long", order_type="market",
        quantity=Decimal("1"), notional=Decimal("100"), limit_price=None,
        reduce_only=False, time_in_force="gtc", is_risk_increasing=True, now=now,
    )
    defaults.update(over)
    return IntentPlan(**defaults)


def test_evaluate_rejected_intent_increments_intents_and_rejection_reason():
    from app.v1.risk.engine import evaluate

    now = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
    # A closed vault (rule_vault_not_paused) rejects before any economic rule.
    context = _risk_context(now, vault=SimpleNamespace(status="paused"))
    plan = _risk_plan(now)

    before_rejected = _count(obs_metrics.INTENTS_TOTAL, result="rejected")
    evaluation = evaluate(context, plan)
    assert evaluation.approved is False
    after_rejected = _count(obs_metrics.INTENTS_TOTAL, result="rejected")
    assert after_rejected == before_rejected + 1

    error_code = evaluation.code.value
    before_reason = _count(obs_metrics.INTENT_REJECTIONS_TOTAL, error_code=error_code)
    evaluate(context, plan)
    after_reason = _count(obs_metrics.INTENT_REJECTIONS_TOTAL, error_code=error_code)
    assert after_reason == before_reason + 1


def test_evaluate_approved_intent_increments_only_the_approved_counter():
    from app.v1.risk.engine import evaluate

    now = datetime(2026, 7, 24, 12, 0, tzinfo=timezone.utc)
    context = _risk_context(now)
    plan = _risk_plan(now)

    before_approved = _count(obs_metrics.INTENTS_TOTAL, result="approved")
    before_rejected = _count(obs_metrics.INTENTS_TOTAL, result="rejected")
    evaluation = evaluate(context, plan)
    assert evaluation.approved is True
    after_approved = _count(obs_metrics.INTENTS_TOTAL, result="approved")
    after_rejected = _count(obs_metrics.INTENTS_TOTAL, result="rejected")
    assert after_approved == before_approved + 1
    assert after_rejected == before_rejected


# --- Paper execution fills (v1/execution/paper.py) --------------------------


def _paper_vault(session, *, cash="100000") -> "object":
    from app.v1.models import Vault

    row = Vault(agent_id=1, name="metrics-vault", mode="paper", status="active",
                cash_balance=Decimal(cash))
    session.add(row)
    session.flush()
    return row


def _paper_intent(session, subject, **overrides) -> "object":
    from app.v1.models import TradeIntent

    values = {
        "agent_id": subject.agent_id, "agent_version_id": 1, "deployment_id": 1,
        "vault_id": subject.id, "client_intent_id": "metrics-ci", "idempotency_key": "metrics-ik",
        "market": "BTC-PERP", "action": "open", "side": "long", "order_type": "market",
        "requested_quantity": Decimal("10"), "requested_notional": Decimal("1000"),
    }
    values.update(overrides)
    row = TradeIntent(**values)
    session.add(row)
    session.flush()
    return row


def _paper_book():
    from app.v1.execution.model import BookQuote

    return BookQuote(
        bid=Decimal("99"), ask=Decimal("101"), mark=Decimal("100"),
        recent_volume=Decimal("10000000"), synthetic=False,
    )


def test_submit_order_fill_increments_paper_orders_and_fills(session):
    from app.v1.execution.interface import OrderRequest, adapter_for

    subject = _paper_vault(session)
    adapter = adapter_for(session, subject)

    before_orders = _count(obs_metrics.PAPER_ORDERS_TOTAL, fill_status="filled")
    before_fills = _count(obs_metrics.PAPER_FILLS_TOTAL, result="success")
    adapter.submit_order(OrderRequest(
        intent=_paper_intent(session, subject),
        book=_paper_book(), quantity=Decimal("10"), venue="paper", client_order_id="",
    ))
    after_orders = _count(obs_metrics.PAPER_ORDERS_TOTAL, fill_status="filled")
    after_fills = _count(obs_metrics.PAPER_FILLS_TOTAL, result="success")
    assert after_orders == before_orders + 1
    assert after_fills == before_fills + 1


def test_submit_order_failure_increments_execution_failures_and_still_raises(session):
    """A limit order with no limit price fails deep inside the guarded
    pricing step (after the order row already exists) -- exactly the failure
    class `purp_execution_failures_total` exists to surface. The original
    `V1Error` and its message must reach the caller unmodified."""
    from app.v1.errors import V1Error
    from app.v1.execution.interface import OrderRequest, adapter_for

    subject = _paper_vault(session)
    adapter = adapter_for(session, subject)

    before = _count(obs_metrics.EXECUTION_FAILURES_TOTAL, result="failure")
    with pytest.raises(V1Error) as raised:
        adapter.submit_order(OrderRequest(
            intent=_paper_intent(session, subject, order_type="limit", limit_price=None),
            book=_paper_book(),
            quantity=Decimal("10"),
            venue="paper",
            client_order_id="",
        ))
    assert raised.value.message == "a limit order must carry a limit price"
    after = _count(obs_metrics.EXECUTION_FAILURES_TOTAL, result="failure")
    assert after == before + 1


# --- NAV unavailable (v1/vaults/nav.py) -------------------------------------


def test_require_available_increments_nav_unavailable_and_raises(session):
    from app.v1.errors import V1Error
    from app.v1.vaults.nav import NavResult, require_available

    unavailable = NavResult(
        available=False, cash=Decimal(0), position_value=Decimal(0),
        receivables=Decimal(0), liabilities=Decimal(0), accrued_trading_fees=Decimal(0),
        accrued_funding=Decimal(0), accrued_performance_fees=Decimal(0),
        nav_pre_fee=Decimal(0), net_asset_value=Decimal(0), total_shares=Decimal(0),
        share_price=Decimal(0), gross_exposure=Decimal(0), missing_markets=("BTC-PERP",),
        reconciliation={},
    )
    before = _count(obs_metrics.NAV_UNAVAILABLE_TOTAL)
    with pytest.raises(V1Error) as raised:
        require_available(unavailable)
    assert raised.value.code.value == "NAV_UNAVAILABLE"
    after = _count(obs_metrics.NAV_UNAVAILABLE_TOTAL)
    assert after == before + 1


# --- Deposits (v1/vaults/deposits.py) ---------------------------------------


def test_execute_deposit_success_increments_deposits_total(monkeypatch):
    from app.tests.test_phase4_deposits import grant, world  # noqa: F401
    from app.v1.vaults.deposits import execute_deposit

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    from app.config import settings
    from app.models import StrategyAgent
    from app.v1.models import User, Vault
    from app.v1.money import q

    monkeypatch.setattr(settings, "paper_deposits_enabled", True)

    with Session(engine) as session:
        user = User(wallet_address="0x" + "b2" * 20)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address="0x" + "c3" * 20, owner_wallet_address="0x" + "c3" * 20,
            name="Metrics Cat", slug="metrics-cat", status="paper",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name="Metrics Vault", mode="paper", status="active",
            deposits_enabled=True, withdrawals_enabled=True,
            minimum_deposit=q(Decimal("1")), maximum_deposit_per_user=q(Decimal("5000")),
            capacity=q(Decimal("100000")),
        )
        session.add(vault)
        session.flush()
        from app.v1.vaults import paper_balances

        paper_balances.credit(
            session, user_id=user.id, amount=Decimal("10000"),
            entry_type="admin_grant", idempotency_key="metrics-seed",
        )
        session.commit()

        before = _count(obs_metrics.DEPOSITS_TOTAL, result="success")
        execute_deposit(
            session, vault_id=vault.id, user=user, amount=Decimal("100"),
            idempotency_key="metrics-deposit-1", quoted_share_price=None,
            now=datetime.now(timezone.utc),
        )
        after = _count(obs_metrics.DEPOSITS_TOTAL, result="success")
        assert after == before + 1


def test_execute_deposit_failure_increments_failure_and_still_raises(monkeypatch):
    from app.config import settings
    from app.models import StrategyAgent
    from app.v1.errors import V1Error
    from app.v1.models import User, Vault
    from app.v1.vaults.deposits import execute_deposit

    monkeypatch.setattr(settings, "paper_deposits_enabled", True)

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        user = User(wallet_address="0x" + "d4" * 20)
        session.add(user)
        session.flush()
        agent = StrategyAgent(
            owner_address="0x" + "e5" * 20, owner_wallet_address="0x" + "e5" * 20,
            name="Failure Cat", slug="failure-cat", status="paper",
        )
        session.add(agent)
        session.flush()
        vault = Vault(
            agent_id=agent.id, name="Failure Vault", mode="paper", status="active",
            deposits_enabled=False,  # deposits disabled -> _disabled(...) raised
        )
        session.add(vault)
        session.flush()
        session.commit()

        before = _count(obs_metrics.DEPOSITS_TOTAL, result="failure")
        with pytest.raises(V1Error):
            execute_deposit(
                session, vault_id=vault.id, user=user, amount=Decimal("100"),
                idempotency_key="metrics-deposit-fail", quoted_share_price=None,
                now=datetime.now(timezone.utc),
            )
        after = _count(obs_metrics.DEPOSITS_TOTAL, result="failure")
        assert after == before + 1


# --- Accounting invariant failures (v1/vaults/invariants.py) ----------------


def test_raise_alerts_increments_accounting_invariant_failures(session):
    from app.v1.vaults.invariants import InvariantFinding, raise_alerts

    before = _count(obs_metrics.ACCOUNTING_INVARIANT_FAILURES_TOTAL)
    finding = InvariantFinding(
        check="share_supply", vault_id=None, message="mismatch", details={},
    )
    raise_alerts(session, [finding])
    after = _count(obs_metrics.ACCOUNTING_INVARIANT_FAILURES_TOTAL)
    assert after == before + 1


# --- Reconciliation mismatch (services/reconciliation.py) -------------------


def test_record_reconciliation_daily_loss_breach_increments_mismatch(session):
    from app.models import AgentTradingAccount
    from app.services import reconciliation

    account = AgentTradingAccount(
        name="acct", venue_slug="hyperliquid", owner_address="0x" + "a" * 40,
        key_ref="PURP_EXECUTION_KEY_TEST", max_notional_usd=10_000.0,
        max_leverage=3.0, max_daily_loss_usd=1.0,
    )
    session.add(account)
    session.commit()
    session.refresh(account)

    before = _count(obs_metrics.RECONCILIATION_MISMATCH_TOTAL)
    state = {
        "account_value_usd": 9_000.0,  # a 1000 USD drop breaches the 1.0 limit
        "total_notional_usd": 3_000.0,
        "positions": [],
    }
    # First reconciliation of the day sets the baseline (no breach possible on
    # its own); a second, lower reading against that baseline breaches it.
    reconciliation.record_reconciliation(session, account, {
        "account_value_usd": 10_000.0, "total_notional_usd": 3_000.0, "positions": [],
    })
    session.commit()
    reconciled = reconciliation.record_reconciliation(session, account, state)
    session.commit()
    assert reconciled.drift_status == "daily_loss_breached"
    after = _count(obs_metrics.RECONCILIATION_MISMATCH_TOTAL)
    assert after == before + 1


# --- Job runs (main.py's `_record_job_result` -- the exact helper wired into
# every API-process background loop) -----------------------------------------


def test_record_job_result_success_and_failure_paths():
    from app.main import _record_job_result

    before_success = _count(obs_metrics.JOB_RUNS_TOTAL, job="janitor", result="success")
    before_failure = _count(obs_metrics.JOB_RUNS_TOTAL, job="janitor", result="failure")
    before_last_success = _sum_samples(
        obs_metrics.JOB_LAST_SUCCESS_TIMESTAMP, "", job="janitor"
    )

    _record_job_result("janitor", result="success", duration_seconds=0.01)
    after_success = _count(obs_metrics.JOB_RUNS_TOTAL, job="janitor", result="success")
    after_last_success = _sum_samples(
        obs_metrics.JOB_LAST_SUCCESS_TIMESTAMP, "", job="janitor"
    )
    assert after_success == before_success + 1
    assert after_last_success > before_last_success

    _record_job_result("janitor", result="failure", duration_seconds=0.01)
    after_failure = _count(obs_metrics.JOB_RUNS_TOTAL, job="janitor", result="failure")
    assert after_failure == before_failure + 1
    # A failure must never advance the last-success gauge.
    assert (
        _sum_samples(obs_metrics.JOB_LAST_SUCCESS_TIMESTAMP, "", job="janitor")
        == after_last_success
    )

    duration_count = _sum_samples(
        obs_metrics.JOB_DURATION_SECONDS, "_count", job="janitor"
    )
    assert duration_count >= 2


def test_record_job_result_rejects_a_job_name_outside_the_bounded_catalog():
    from app.main import _record_job_result

    with pytest.raises(AssertionError):
        _record_job_result("not_a_real_job", result="success", duration_seconds=0.0)


# --- API-process job loops that call `_record_job_result`/direct metrics
# (agent_worker, source_refresh, reconcile) -- these run in-process (gated by
# settings) and were previously blind on this API's /metrics. Each test drives
# exactly one loop iteration (a patched `asyncio.sleep` raises
# `CancelledError` at the tick boundary to stop the otherwise-infinite loop)
# and asserts `purp_job_runs_total{job=...}` incremented.


def test_agent_worker_loop_one_iteration_increments_job_runs(monkeypatch):
    import app.jobs.agent_worker as agent_worker_module

    async def _fake_run_due_deployments_once():
        return {"claimed": 0, "evaluated": 0, "skipped": 0, "failed": 0, "errors": []}

    monkeypatch.setattr(
        agent_worker_module.asyncio, "to_thread",
        lambda fn, *a, **kw: _fake_run_due_deployments_once(),
    )

    async def _boom_sleep(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(agent_worker_module.asyncio, "sleep", _boom_sleep)

    before = _count(obs_metrics.JOB_RUNS_TOTAL, job="agent_worker", result="success")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agent_worker_module.agent_worker_loop())
    after = _count(obs_metrics.JOB_RUNS_TOTAL, job="agent_worker", result="success")
    assert after == before + 1


def test_source_refresh_loop_one_iteration_increments_job_runs(monkeypatch):
    import app.main as main_module
    from app.services import source_ingestion

    async def _fake_refresh_due_sources(*a, **kw):
        return {"due": 0, "refreshed": 0, "changed": 0, "failed": 0}

    monkeypatch.setattr(source_ingestion, "refresh_due_sources", _fake_refresh_due_sources)

    async def _boom_sleep(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(main_module.asyncio, "sleep", _boom_sleep)

    before = _count(obs_metrics.JOB_RUNS_TOTAL, job="source_refresh", result="success")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main_module._source_refresh_loop())
    after = _count(obs_metrics.JOB_RUNS_TOTAL, job="source_refresh", result="success")
    assert after == before + 1


def test_reconciliation_loop_one_iteration_increments_job_runs(monkeypatch):
    import app.main as main_module
    from app.services import reconciliation

    async def _fake_reconcile_due_accounts(*a, **kw):
        return {"due": 0, "reconciled": 0, "failures": []}

    monkeypatch.setattr(
        reconciliation, "reconcile_due_accounts", _fake_reconcile_due_accounts
    )

    async def _boom_sleep(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(main_module.asyncio, "sleep", _boom_sleep)

    before = _count(obs_metrics.JOB_RUNS_TOTAL, job="reconcile", result="success")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main_module._reconciliation_loop())
    after = _count(obs_metrics.JOB_RUNS_TOTAL, job="reconcile", result="success")
    assert after == before + 1


# --- SSE connections (v1/sse.py) --------------------------------------------


class _ImmediateDisconnectRequest:
    """A fake request that reports disconnected on the very first poll."""

    async def is_disconnected(self) -> bool:
        return True


def test_stream_agent_events_increments_then_decrements_sse_connections():
    from app.v1.sse import stream_agent_events

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    async def _drive():
        before = _sum_samples(obs_metrics.SSE_CONNECTIONS, "")
        agen = stream_agent_events(
            _ImmediateDisconnectRequest(), engine, agent_id=1, last_event_id=0
        )
        # The generator increments the gauge before its first suspension point
        # and is immediately told the client has disconnected, so consuming it
        # to exhaustion covers exactly one connect + one disconnect.
        async for _ in agen:
            pass  # pragma: no cover - no events exist for this agent
        after = _sum_samples(obs_metrics.SSE_CONNECTIONS, "")
        assert after == before

    asyncio.run(_drive())


def test_stream_agent_events_error_increments_sse_errors_and_still_raises():
    from app.v1.sse import stream_agent_events

    class _BoomRequest:
        async def is_disconnected(self) -> bool:
            raise RuntimeError("boom")

    async def _drive():
        before = _count(obs_metrics.SSE_ERRORS_TOTAL)
        agen = stream_agent_events(_BoomRequest(), object(), agent_id=1, last_event_id=0)
        with pytest.raises(RuntimeError):
            async for _ in agen:
                pass
        after = _count(obs_metrics.SSE_ERRORS_TOTAL)
        assert after == before + 1

    asyncio.run(_drive())
