from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine

from app.config import settings
from app.models import AgentTradingAccount, PositionReconciliation
from app.services.execution import create_execution_intent, sync_hyperliquid_intent


def _engine():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    return engine


def _row():
    return {
        "market_id": "hyperliquid:SOL",
        "symbol": "SOL",
        "base_asset": "SOL",
        "venue": "Hyperliquid",
        "venue_slug": "hyperliquid",
        "price": 100.0,
        "annualized_funding": 0.1,
        "spread_bps": 2.0,
        "depth_10bps_bid": 1_000_000.0,
        "depth_10bps_ask": 1_000_000.0,
        "depth_50bps_bid": 5_000_000.0,
        "depth_50bps_ask": 5_000_000.0,
        "open_interest_usd": 100_000_000.0,
        "quality_score": 90.0,
        "interest_score": 80.0,
        "risk_score": 80.0,
        "liquidity_score": 90.0,
        "stale": False,
        "age_seconds": 10.0,
    }


def _policy():
    return {
        "side": "long", "account_equity_usd": 100_000.0,
        "signal_confidence": 0.5, "requested_leverage": 2.0,
        "max_leverage": 3.0, "max_position_pct": 0.1,
        "risk_budget_pct": 0.01, "stop_distance_pct": 0.05,
        "holding_hours": 8.0, "max_slippage_bps": 30.0,
        "max_abs_annualized_funding": 1.0, "min_execution_score": 40.0,
        "require_fresh": True, "reject_low_confidence": True,
    }


def _account(session, **overrides):
    data = {
        "name": "test", "venue_slug": "hyperliquid",
        "owner_address": "0x" + "1" * 40, "agent_address": "0x" + "2" * 40,
        "key_ref": "PURP_EXECUTION_KEY_TEST", "max_notional_usd": 20_000,
        "max_leverage": 3.0, "max_daily_loss_usd": 2_000,
    }
    data.update(overrides)
    account = AgentTradingAccount(**data)
    session.add(account)
    session.commit()
    session.refresh(account)
    return account


def test_execution_is_default_off_and_idempotent():
    previous = settings.execution_enabled
    settings.execution_enabled = False
    try:
        with Session(_engine()) as session:
            account = _account(session)
            first = create_execution_intent(
                session, account=account, idempotency_key="same-request-1",
                row=_row(), policy=_policy(), reduce_only=False,
            )
            second = create_execution_intent(
                session, account=account, idempotency_key="same-request-1",
                row=_row(), policy=_policy(), reduce_only=False,
            )
            assert first.status == "blocked_execution_disabled"
            assert second.id == first.id
    finally:
        settings.execution_enabled = previous


def test_kill_switch_rejects_before_executor():
    with Session(_engine()) as session:
        account = _account(session, kill_switch=True)
        intent = create_execution_intent(
            session, account=account, idempotency_key="killed-request",
            row=_row(), policy=_policy(), reduce_only=False,
        )
        assert intent.status == "rejected"
        assert "kill_switch_enabled" in intent.error


def test_live_gate_can_submit_through_injected_executor():
    class FakeExecutor:
        def submit_ioc(self, account, intent):
            return {"status": "ok", "response": {"data": {"statuses": [{"filled": {"oid": 42}}]}}}

    previous = settings.execution_enabled
    settings.execution_enabled = True
    try:
        with Session(_engine()) as session:
            account = _account(session)
            intent = create_execution_intent(
                session, account=account, idempotency_key="live-request-1",
                row=_row(), policy=_policy(), reduce_only=False, executor=FakeExecutor(),
            )
            assert intent.status == "submitted"
            assert intent.venue_order_id == "42"
    finally:
        settings.execution_enabled = previous


def test_portfolio_exposure_cannot_be_bypassed_by_small_orders():
    with Session(_engine()) as session:
        account = _account(session, max_notional_usd=10_000)
        session.add(PositionReconciliation(
            account_id=account.id, account_value_usd=100_000,
            total_notional_usd=9_500, position_count=1, drift_status="within_policy",
        ))
        session.commit()
        intent = create_execution_intent(
            session, account=account, idempotency_key="aggregate-risk-1",
            row=_row(), policy=_policy(), reduce_only=False,
        )
        assert intent.status == "rejected"
        assert "portfolio_notional_limit" in intent.error


def test_sync_persists_fills_idempotently_and_computes_vwap():
    class FakeAdapter:
        async def fetch_order_lifecycle(self, address, oid, start_time_ms):
            from datetime import datetime, timezone
            return {
                "status": "filled",
                "raw_status": {"status": "order"},
                "fills": [
                    {"venue_fill_id": "fill-1", "venue_order_id": oid, "coin": "SOL", "side": "long",
                     "size": 1.0, "price": 100.0, "fee_usd": 0.05, "realized_pnl_usd": 0.0,
                     "timestamp": datetime.now(timezone.utc), "raw": {"tid": "fill-1"}},
                    {"venue_fill_id": "fill-2", "venue_order_id": oid, "coin": "SOL", "side": "long",
                     "size": 3.0, "price": 104.0, "fee_usd": 0.15, "realized_pnl_usd": 0.0,
                     "timestamp": datetime.now(timezone.utc), "raw": {"tid": "fill-2"}},
                ],
            }

    import asyncio
    previous = settings.execution_enabled
    settings.execution_enabled = True
    try:
        with Session(_engine()) as session:
            account = _account(session)
            class Submitter:
                def submit_ioc(self, account, intent):
                    return {"status": "ok", "response": {"data": {"statuses": [{"filled": {"oid": 42}}]}}}
            intent = create_execution_intent(
                session, account=account, idempotency_key="sync-request-1",
                row=_row(), policy=_policy(), reduce_only=False, executor=Submitter(),
            )
            asyncio.run(sync_hyperliquid_intent(session, intent, FakeAdapter()))
            asyncio.run(sync_hyperliquid_intent(session, intent, FakeAdapter()))
            assert intent.status == "filled"
            assert intent.filled_size == 4.0
            assert intent.average_fill_price == 103.0
            assert intent.fees_usd == 0.2
    finally:
        settings.execution_enabled = previous
