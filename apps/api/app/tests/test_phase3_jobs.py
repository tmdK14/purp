"""Phase 3 background jobs: the paper engine and the runtime-disconnect wiring.

The property this file protects is that every job is safe to run twice, on two
workers, or after a crash: a second pass over an unchanged world writes nothing
and emits nothing. Each test therefore runs the job twice and asserts the end
state -- the domain tables *and* the emitted events -- is identical.

Market data is never fetched upstream. The shared normalized cache
(``queries.get_rows_snapshot``) is replaced with a deterministic in-memory row
so a fill is a function of the snapshot that priced it and nothing else.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import count

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.models import AgentDeployment, StrategyAgent
from app.services import queries
from app.v1.execution.interface import OrderRequest, adapter_for
from app.v1.execution.model import BookQuote
from app.v1.models import (
    Fill,
    Order,
    Position,
    PositionFundingAccrual,
    RuntimeEvent,
    TradeIntent,
    Vault,
    VaultRiskState,
    VaultTransaction,
)
from app.v1.money import add, mul, q, sub

from app.jobs import paper_engine


NOW = datetime(2026, 7, 24, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as open_session:
        yield open_session


# --- market-cache stand-in ------------------------------------------------


def market_row(
    market="BTC-PERP",
    *,
    price="100",
    bid="99.5",
    ask="100.5",
    volume="10000000",
    funding_rate="0.0001",
    stale=False,
) -> dict:
    return {
        "symbol": market,
        "market_id": f"paper:{market}",
        "venue_slug": "paper",
        "price": Decimal(price),
        "age_seconds": None if stale else 0.0,
        "stale": stale,
        "timestamp": NOW,
        "orderbook_timestamp": NOW,
        "orderbook_age_seconds": 0.0,
        "best_bid": Decimal(bid),
        "best_ask": Decimal(ask),
        "spread_bps": Decimal("1"),
        "volume_24h": Decimal(volume),
        "funding_rate": None if funding_rate is None else Decimal(funding_rate),
    }


def install_market(monkeypatch, *rows: dict) -> None:
    snapshot = queries.RowsCacheSnapshot(rows=list(rows), age_seconds=0.0, generation=1)
    monkeypatch.setattr(queries, "get_rows_snapshot", lambda session: snapshot)


# --- fixtures mirroring the execution-adapter suite -----------------------

_counter = count()


def vault(session: Session, *, mode="paper", cash="100000", agent_id=1, status="active") -> Vault:
    row = Vault(agent_id=agent_id, name=f"vault-{agent_id}", mode=mode, status=status,
                cash_balance=q(Decimal(cash)))
    session.add(row)
    session.flush()
    return row


def intent(session: Session, subject: Vault, **overrides) -> TradeIntent:
    tag = str(next(_counter))
    values = {
        "agent_id": subject.agent_id, "agent_version_id": 1, "deployment_id": 1,
        "vault_id": subject.id, "client_intent_id": f"c{tag}", "idempotency_key": f"k{tag}",
        "market": "BTC-PERP", "action": "open", "side": "long", "order_type": "market",
        "requested_quantity": q(Decimal("10")), "requested_notional": q(Decimal("1000")),
    }
    values.update(overrides)
    row = TradeIntent(**values)
    session.add(row)
    session.flush()
    return row


def book(bid="99", ask="101", mark="100", volume="10000000") -> BookQuote:
    return BookQuote(bid=q(Decimal(bid)), ask=q(Decimal(ask)), mark=q(Decimal(mark)),
                     recent_volume=q(Decimal(volume)), synthetic=False)


def seed_position(session: Session, subject: Vault, *, market="BTC-PERP", side="long",
                  quantity="10", entry="100", mark="100") -> Position:
    row = Position(
        vault_id=subject.id, agent_id=subject.agent_id, market=market, side=side,
        quantity=q(Decimal(quantity)), entry_price=q(Decimal(entry)),
        mark_price=q(Decimal(mark)), notional=q(mul(Decimal(quantity), Decimal(mark))),
        status="open",
    )
    session.add(row)
    session.flush()
    return row


def stored(value: Decimal) -> Decimal:
    """``value`` as this suite's SQLite ``Numeric(38, 18)`` column returns it.

    ``Numeric(38, 18)`` has no SQLite representation, so a value read back from a
    weakly-referenced identity-map row round-trips through a float. Production is
    PostgreSQL, where this is the identity. Mirrors the execution-adapter suite.
    """
    return q(Decimal("%.18f" % float(value)))


def snapshot(session: Session, model) -> list[tuple]:
    session.flush()
    columns = [getattr(model, name) for name in model.model_fields]
    return [tuple(row) for row in session.exec(select(*columns).order_by(model.id)).all()]


def deposit(session: Session, subject: Vault, amount: str) -> None:
    session.add(VaultTransaction(
        vault_id=subject.id, user_id=1, transaction_type="deposit", asset="USDC",
        asset_amount=q(Decimal(amount)), status="completed",
        idempotency_key=f"dep-{next(_counter)}",
    ))
    session.flush()


# --- mark prices ----------------------------------------------------------


def test_mark_prices_marks_open_positions_from_fresh_cache(session, monkeypatch):
    install_market(monkeypatch, market_row(price="120", bid="119.5", ask="120.5"))
    subject = vault(session)
    seed_position(session, subject, mark="100")

    marked = paper_engine.update_mark_prices(session, now=NOW)

    assert marked == 1
    held = session.exec(select(Position)).one()
    assert held.mark_price == q(Decimal("120"))
    # long 10 @ entry 100 marked at 120 -> +200 unrealized, notional 1200.
    assert held.unrealized_pnl == q(Decimal("200"))
    assert held.notional == q(Decimal("1200"))


def test_mark_prices_run_twice_is_identical(session, monkeypatch):
    install_market(monkeypatch, market_row(price="120", bid="119.5", ask="120.5"))
    subject = vault(session)
    seed_position(session, subject, mark="100")

    assert paper_engine.update_mark_prices(session, now=NOW) == 1
    after_first = snapshot(session, Position)
    # Second pass sees the mark already applied and must be a no-op.
    assert paper_engine.update_mark_prices(session, now=NOW) == 0
    assert snapshot(session, Position) == after_first


def test_mark_prices_emits_changed_only_on_actual_change(session, monkeypatch):
    install_market(monkeypatch, market_row(price="120", bid="119.5", ask="120.5"))
    subject = vault(session)
    _seed_agent(session, agent_id=subject.agent_id)
    seed_position(session, subject, mark="100")

    paper_engine.update_mark_prices(session, now=NOW)
    paper_engine.update_mark_prices(session, now=NOW)

    events = session.exec(
        select(RuntimeEvent).where(RuntimeEvent.event_type == "runtime.position.changed")
    ).all()
    assert len(events) == 1


def test_mark_prices_skips_stale_markets(session, monkeypatch):
    install_market(monkeypatch, market_row(price="120", stale=True))
    subject = vault(session)
    seed_position(session, subject, mark="100")

    assert paper_engine.update_mark_prices(session, now=NOW) == 0
    held = session.exec(select(Position)).one()
    assert held.mark_price == q(Decimal("100"))  # untouched


# --- limit-order evaluation -----------------------------------------------


def _rest_a_buy_limit(session, subject, *, limit="90") -> Order:
    """Submit a gtc buy limit that does not cross the submission book, so it rests."""
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(OrderRequest(
        intent=intent(session, subject, order_type="limit", limit_price=q(Decimal(limit))),
        book=book(bid="99", ask="101", mark="100"),
        quantity=q(Decimal("10")), venue="paper", client_order_id="",
        filled_at=NOW,
    ))
    assert result.status == "submitted"
    assert result.fills == ()
    return session.get(Order, result.order_id)


def test_a_crossing_gtc_limit_fills_on_the_job_with_fees_and_events(session, monkeypatch):
    subject = vault(session)
    _seed_agent(session, agent_id=subject.agent_id)
    resting = _rest_a_buy_limit(session, subject, limit="90")
    # The market falls to where a buy at 90 crosses the ask.
    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5"))

    filled = paper_engine.evaluate_pending_limit_orders(session, now=NOW)

    assert filled == 1
    order = session.get(Order, resting.id)
    assert order.status == "filled"
    assert order.filled_quantity == q(Decimal("10"))
    assert order.fees_paid > q(Decimal("0"))
    # The fill settled into a position and moved cash by the fee.
    position = session.exec(select(Position)).one()
    assert position.quantity == q(Decimal("10"))
    assert q(subject.cash_balance) < q(Decimal("100000"))
    fill_events = session.exec(
        select(RuntimeEvent).where(RuntimeEvent.event_type == "runtime.order.fill")
    ).all()
    assert len(fill_events) == 1


def test_limit_evaluation_never_double_fills(session, monkeypatch):
    subject = vault(session)
    resting = _rest_a_buy_limit(session, subject, limit="90")
    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5"))

    assert paper_engine.evaluate_pending_limit_orders(session, now=NOW) == 1
    positions_after = snapshot(session, Position)
    vaults_after = snapshot(session, Vault)
    fills_after = snapshot(session, Fill)

    assert paper_engine.evaluate_pending_limit_orders(session, now=NOW) == 0
    assert snapshot(session, Position) == positions_after
    assert snapshot(session, Vault) == vaults_after
    assert snapshot(session, Fill) == fills_after


def test_a_partially_filled_resting_order_never_double_settles(session, monkeypatch):
    """The no-double-settle property, on the path that actually risks it.

    A thin book fills only part of the order, so it stays ``partially_filled``
    and is re-selected next pass. Within the same hour the fill deduplicates in
    ``record_fill`` and returns ``None`` -- settling on that ``None`` would apply
    the same quote's position and cash a second time.
    """
    subject = vault(session)
    resting = _rest_a_buy_limit(session, subject, limit="90")
    # A thin book: one window absorbs far less than the resting size.
    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5",
                                           volume="200000"))

    assert paper_engine.evaluate_pending_limit_orders(session, now=NOW) == 1
    order = session.get(Order, resting.id)
    assert order.status == "partially_filled"
    positions_after = snapshot(session, Position)
    vaults_after = snapshot(session, Vault)
    fills_after = snapshot(session, Fill)

    # Same hour, same window: the fill is a replay and nothing may move again.
    assert paper_engine.evaluate_pending_limit_orders(session, now=NOW) == 0
    assert snapshot(session, Position) == positions_after
    assert snapshot(session, Vault) == vaults_after
    assert snapshot(session, Fill) == fills_after


def test_ioc_and_fok_never_rest_so_the_job_never_sees_them(session, monkeypatch):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    for tif in ("ioc", "fok"):
        adapter.submit_order(OrderRequest(
            intent=intent(session, subject, order_type="limit",
                          limit_price=q(Decimal("90")), time_in_force=tif),
            book=book(), quantity=q(Decimal("10")), venue="paper", client_order_id="",
            filled_at=NOW,
        ))
    # None of them rest: every one is terminal (cancelled), so the job selects nothing.
    resting = session.exec(
        select(Order).where(Order.status.not_in(("filled", "cancelled", "rejected",
                                                 "failed", "expired")))
    ).all()
    assert resting == []

    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5"))
    assert paper_engine.evaluate_pending_limit_orders(session, now=NOW) == 0


def test_shadow_resting_order_fills_without_touching_positions_or_cash(session, monkeypatch):
    shadow = vault(session, agent_id=2, mode="shadow")
    adapter = adapter_for(session, shadow)
    result = adapter.submit_order(OrderRequest(
        intent=intent(session, shadow, order_type="limit", limit_price=q(Decimal("90"))),
        book=book(bid="99", ask="101", mark="100"),
        quantity=q(Decimal("10")), venue="hyperliquid", client_order_id="",
        filled_at=NOW,
    ))
    assert result.status == "submitted"
    install_market(monkeypatch, market_row(price="88", bid="87.5", ask="88.5"))

    positions_before = snapshot(session, Position)
    vaults_before = snapshot(session, Vault)

    filled = paper_engine.evaluate_pending_limit_orders(session, now=NOW)

    # The shadow order records a fill, but nothing settles into money.
    assert filled == 1
    order = session.get(Order, result.order_id)
    assert order.status == "filled"
    assert len(session.exec(select(Fill).where(Fill.order_id == order.id)).all()) == 1
    assert snapshot(session, Position) == positions_before
    assert snapshot(session, Vault) == vaults_before


# --- funding --------------------------------------------------------------


def test_funding_accrues_once_per_hour_and_applies_to_the_position_once(session, monkeypatch):
    install_market(monkeypatch, market_row(funding_rate="0.0001"))
    subject = vault(session)
    position = seed_position(session, subject, quantity="10", entry="100", mark="100")

    first = paper_engine.accrue_funding(session, now=NOW)
    second = paper_engine.accrue_funding(session, now=NOW)

    assert first == 1
    assert second == 0
    accruals = session.exec(select(PositionFundingAccrual)).all()
    assert len(accruals) == 1
    # rate 0.0001 * notional 1000 * (1h / 8h) = 0.0125, a long pays it.
    # ``position`` is strongly referenced, so the identity map hands back the
    # exact in-memory row; the accrual is only weakly held and round-trips.
    held = session.get(Position, position.id)
    assert accruals[0].amount == stored(Decimal("-0.0125"))
    assert held.funding_paid == q(Decimal("-0.0125"))
    assert held.realized_pnl == q(Decimal("-0.0125"))


def test_funding_signs_a_short_the_other_way(session, monkeypatch):
    install_market(monkeypatch, market_row(funding_rate="0.0001"))
    subject = vault(session)
    seed_position(session, subject, side="short", quantity="10", entry="100", mark="100")

    paper_engine.accrue_funding(session, now=NOW)

    held = session.exec(select(Position)).one()
    assert held.funding_paid == stored(Decimal("0.0125"))


def test_funding_run_twice_leaves_identical_state(session, monkeypatch):
    install_market(monkeypatch, market_row(funding_rate="0.0001"))
    subject = vault(session)
    seed_position(session, subject)

    paper_engine.accrue_funding(session, now=NOW)
    positions_after = snapshot(session, Position)
    accruals_after = snapshot(session, PositionFundingAccrual)
    paper_engine.accrue_funding(session, now=NOW)
    assert snapshot(session, Position) == positions_after
    assert snapshot(session, PositionFundingAccrual) == accruals_after


# --- expiry ---------------------------------------------------------------


def test_expiry_flips_only_overdue_non_terminal_orders(session, monkeypatch):
    subject = vault(session)
    overdue = _rest_a_buy_limit(session, subject, limit="90")
    overdue.expires_at = NOW - timedelta(minutes=1)
    future = _rest_a_buy_limit(session, subject, limit="90")
    future.expires_at = NOW + timedelta(hours=1)
    never = _rest_a_buy_limit(session, subject, limit="90")  # expires_at None
    session.flush()

    expired = paper_engine.expire_orders(session, now=NOW)

    assert expired == 1
    assert session.get(Order, overdue.id).status == "expired"
    assert session.get(Order, future.id).status == "submitted"
    assert session.get(Order, never.id).status == "submitted"
    # Idempotent: the already-expired order is terminal and not touched again.
    assert paper_engine.expire_orders(session, now=NOW) == 0


def test_expiry_never_touches_a_terminal_order(session, monkeypatch):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    done = adapter.submit_order(OrderRequest(
        intent=intent(session, subject), book=book(), quantity=q(Decimal("10")),
        venue="paper", client_order_id="", filled_at=NOW,
    ))
    order = session.get(Order, done.order_id)
    assert order.status == "filled"
    order.expires_at = NOW - timedelta(minutes=1)
    session.flush()

    assert paper_engine.expire_orders(session, now=NOW) == 0
    assert session.get(Order, order.id).status == "filled"


# --- consistency checks ---------------------------------------------------


def test_consistency_detects_a_corrupted_position(session, monkeypatch):
    subject = vault(session)
    # A position with no fills backing it: its quantity is a fiction.
    seed_position(session, subject, quantity="5")

    findings = paper_engine.run_consistency_checks(session)

    assert any("position" in f.lower() for f in findings)


def test_consistency_is_clean_for_a_position_built_from_fills(session, monkeypatch):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(OrderRequest(
        intent=intent(session, subject), book=book(), quantity=q(Decimal("10")),
        venue="paper", client_order_id="", filled_at=NOW,
    ))
    assert paper_engine.run_consistency_checks(session) == []


def test_consistency_detects_a_cash_mismatch(session, monkeypatch):
    subject = vault(session, cash="100000")
    deposit(session, subject, "100000")
    session.commit()
    # Move cash on the row without any settlement to justify it.
    session.connection().execute(
        text("UPDATE vaults SET cash_balance = 99999 WHERE id = :id"), {"id": subject.id}
    )
    session.commit()

    findings = paper_engine.run_consistency_checks(session)
    assert any("cash" in f.lower() for f in findings)


def test_consistency_detects_an_overfilled_order(session, monkeypatch):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    done = adapter.submit_order(OrderRequest(
        intent=intent(session, subject), book=book(), quantity=q(Decimal("10")),
        venue="paper", client_order_id="", filled_at=NOW,
    ))
    session.commit()
    session.connection().execute(
        text("UPDATE orders SET filled_quantity = 25 WHERE id = :id"), {"id": done.order_id}
    )
    session.commit()

    findings = paper_engine.run_consistency_checks(session)
    assert any("fill" in f.lower() or "quantity" in f.lower() for f in findings)


def test_consistency_detects_open_positions_on_a_closed_vault(session, monkeypatch):
    subject = vault(session, status="closed")
    seed_position(session, subject, quantity="10")
    # Back the quantity with a matching fill so only the closed-vault rule fires.
    order = Order(trade_intent_id=1, vault_id=subject.id, agent_id=subject.agent_id,
                  market="BTC-PERP", side="long", action="open", order_type="market",
                  quantity=q(Decimal("10")), filled_quantity=q(Decimal("10")),
                  remaining_quantity=q(Decimal("0")), status="filled")
    session.add(order)
    session.flush()
    session.add(Fill(order_id=order.id, venue_fill_id="f1", quantity=q(Decimal("10")),
                     price=q(Decimal("100")), notional=q(Decimal("1000")), fee=q(Decimal("0")),
                     filled_at=NOW))
    session.flush()

    findings = paper_engine.run_consistency_checks(session)
    assert any("closed vault" in f.lower() for f in findings)


# --- the cycle ------------------------------------------------------------


def test_run_paper_engine_cycle_returns_per_job_counts(session, monkeypatch):
    install_market(monkeypatch, market_row(price="120", bid="119.5", ask="120.5",
                                           funding_rate="0.0001"))
    subject = vault(session)
    seed_position(session, subject, mark="100")

    counts = paper_engine.run_paper_engine_cycle(session, now=NOW)

    assert set(counts) >= {"marked", "filled", "funded", "expired", "consistency_findings"}
    assert counts["marked"] == 1
    assert counts["funded"] == 1


def test_run_paper_engine_cycle_run_twice_is_identical(session, monkeypatch):
    install_market(monkeypatch, market_row(price="120", bid="119.5", ask="120.5",
                                           funding_rate="0.0001"))
    subject = vault(session)
    seed_position(session, subject, mark="100")

    paper_engine.run_paper_engine_cycle(session, now=NOW)
    positions_after = snapshot(session, Position)
    vaults_after = snapshot(session, Vault)
    accruals_after = snapshot(session, PositionFundingAccrual)

    paper_engine.run_paper_engine_cycle(session, now=NOW)
    assert snapshot(session, Position) == positions_after
    assert snapshot(session, Vault) == vaults_after
    assert snapshot(session, PositionFundingAccrual) == accruals_after


# --- runtime-disconnect wiring --------------------------------------------


def _seed_agent(session: Session, *, agent_id=1, status="running", heartbeat=None) -> AgentDeployment:
    """A strategy agent and one deployment, enough to drive the health monitor."""
    existing = session.get(StrategyAgent, agent_id)
    if existing is None:
        session.add(StrategyAgent(id=agent_id, owner_address="0xowner", name="agent"))
        session.flush()
    deployment = AgentDeployment(
        agent_id=agent_id, spec_hash="h", owner_address="0xowner", status=status,
        mode="paper", agent_version_id=1, state_version=1,
        last_heartbeat_at=heartbeat,
    )
    session.add(deployment)
    session.flush()
    return deployment


def test_disconnect_wiring_calls_on_runtime_disconnected_once_per_transition(session, monkeypatch):
    from app.jobs import runtime_health

    calls: list[int] = []
    _orig = runtime_health.on_runtime_disconnected
    monkeypatch.setattr(runtime_health, "on_runtime_disconnected",
                        lambda s, d: (calls.append(d.id), _orig(s, d))[1])

    # A degraded deployment old enough to cross the disconnected cutoff.
    deployment = _seed_agent(session, agent_id=1, status="degraded",
                             heartbeat=datetime(2020, 1, 1, tzinfo=timezone.utc))
    subject = vault(session, agent_id=1)
    working = Order(trade_intent_id=1, vault_id=subject.id, agent_id=1, market="BTC-PERP",
                    side="long", action="open", order_type="market",
                    quantity=q(Decimal("10")), status="submitted")
    session.add(working)
    session.commit()

    changed = runtime_health.transition_stale_deployments_once(session)
    assert changed == 1
    assert calls == [deployment.id]
    # The disconnect cancelled the working order and locked the vault close-only.
    assert session.get(Order, working.id).status == "cancelled"
    state = session.get(VaultRiskState, subject.id)
    assert state is not None and state.close_only_reason == "disconnected"

    # A second scan sees a disconnected deployment (no longer running/degraded)
    # and must not fire the wiring again.
    again = runtime_health.transition_stale_deployments_once(session)
    assert again == 0
    assert calls == [deployment.id]


def test_a_degraded_transition_does_not_fire_the_disconnect_wiring(session, monkeypatch):
    from app.jobs import runtime_health
    from app.config import settings

    calls: list[int] = []
    _orig = runtime_health.on_runtime_disconnected
    monkeypatch.setattr(runtime_health, "on_runtime_disconnected",
                        lambda s, d: (calls.append(d.id), _orig(s, d))[1])

    # Running, old enough to degrade but not to disconnect.
    from app.v1.heartbeat import database_now
    now = database_now(session)
    heartbeat = now - timedelta(seconds=settings.runtime_degraded_seconds + 1)
    _seed_agent(session, agent_id=1, status="running", heartbeat=heartbeat)
    session.commit()

    changed = runtime_health.transition_stale_deployments_once(session)
    assert changed == 1
    assert calls == []


def test_consistency_checks_report_and_never_repair(session, monkeypatch):
    """The check is a witness, not a surgeon: every finding leaves the rows alone.

    A "helpful" check that silently repaired a corrupted position would erase
    the very evidence an operator needs, so this pins byte-identical state
    across the run for every table the checks read.
    """
    subject = vault(session)
    seed_position(session, subject, quantity="5")   # fiction: no backing fills
    subject.status = "closed"                        # open position on closed vault
    subject.cash_balance = q(Decimal("123.456"))     # unexplained cash
    session.add(subject)
    session.flush()

    before = {
        model.__name__: snapshot(session, model)
        for model in (Vault, Position, Order, Fill)
    }
    findings = paper_engine.run_consistency_checks(session)
    after = {
        model.__name__: snapshot(session, model)
        for model in (Vault, Position, Order, Fill)
    }

    assert findings, "the seeded corruption must be detected"
    assert after == before, "a consistency check must never mutate state"
