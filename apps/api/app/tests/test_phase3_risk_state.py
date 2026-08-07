"""Phase 3 risk-state transitions.

These tests pin the behaviour of ``app.v1.risk.state``: the close-only
entry/exit machine, the daily-loss and drawdown breaches, the runtime
disconnect (which cancels orders but never touches a position), the UTC day
roll, and the owner-gated manual clear. They are deliberately decoupled from the
market-data machinery -- the transition handlers only read a handful of context
fields, so a :class:`RiskContext` is assembled directly with placeholders for
everything they do not touch.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.models import AgentDeployment, StrategyAgent
from app.v1.models import (
    AgentVersion,
    Order,
    Position,
    RuntimeEvent,
    TradeIntent,
    User,
    Vault,
    VaultRiskLimits,
    VaultRiskState,
)
from app.v1.money import q, qs
from app.v1.risk import RiskContext
from app.v1.risk.state import (
    clear_close_only,
    ensure_risk_state,
    enter_close_only,
    on_daily_loss_breached,
    on_drawdown_breached,
    on_runtime_disconnected,
    roll_risk_day,
)


OWNER = "0x" + "a" * 40
STRANGER = "0x" + "b" * 40


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as open_session:
        user = User(wallet_address=OWNER)
        open_session.add(user)
        open_session.flush()
        agent = StrategyAgent(
            owner_address=OWNER,
            owner_wallet_address=OWNER,
            owner_user_id=user.id,
            name="Risk State Cat",
            slug="risk-state-cat",
            status="restricted_live",
        )
        open_session.add(agent)
        open_session.flush()
        version = AgentVersion(agent_id=agent.id, version_number=1, activated_at=now)
        vault = Vault(
            agent_id=agent.id,
            name="Risk State Vault",
            base_asset="USDC",
            mode="restricted_live",
            status="active",
            cash_balance=Decimal("9000"),
            net_asset_value=Decimal("10000"),
        )
        open_session.add_all([version, vault])
        open_session.flush()
        limits = VaultRiskLimits(vault_id=vault.id, max_leverage=Decimal("3"))
        deployment = AgentDeployment(
            agent_id=agent.id,
            agent_version_id=version.id,
            spec_hash="risk-state-spec",
            owner_address=OWNER,
            idempotency_key="risk-state-deployment",
            mode="restricted_live",
            environment="restricted_live",
            status="running",
        )
        open_session.add_all([limits, deployment])
        open_session.commit()

        open_session.seeded = {
            "agent_id": agent.id,
            "version_id": version.id,
            "vault_id": vault.id,
            "deployment_id": deployment.id,
        }
        yield open_session


def _context(session, *, nav, day_start_nav, peak_nav, state):
    """A RiskContext carrying only the fields the transition handlers read."""
    seeded = session.seeded
    return RiskContext(
        principal=None,
        deployment=session.get(AgentDeployment, seeded["deployment_id"]),
        agent=session.get(StrategyAgent, seeded["agent_id"]),
        vault=session.get(Vault, seeded["vault_id"]),
        limits=None,
        state=state,
        nav=q(nav),
        cash_balance=q(Decimal("0")),
        positions={},
        market=None,
        market_freshness_seconds=0,
        market_is_stale=False,
        day_start_nav=q(day_start_nav),
        peak_nav=q(peak_nav),
        recent_order_count=0,
        last_intent_at=None,
        now=datetime.now(timezone.utc),
    )


def _vault(session) -> Vault:
    return session.get(Vault, session.seeded["vault_id"])


def _events(session, event_type: str):
    return session.exec(
        select(RuntimeEvent).where(RuntimeEvent.event_type == event_type)
    ).all()


# --- ensure_risk_state ----------------------------------------------------


def test_ensure_creates_the_row_once(session):
    state = ensure_risk_state(session, _vault(session))
    assert state.vault_id == session.seeded["vault_id"]
    again = ensure_risk_state(session, _vault(session))
    assert again is state
    rows = session.exec(select(VaultRiskState)).all()
    assert len(rows) == 1


def test_ensure_defaults_match_the_context_transient_default(session):
    state = ensure_risk_state(session, _vault(session))
    assert state.close_only is False
    assert state.close_only_reason == ""
    assert state.requires_manual_reset is False
    assert state.state_version == 0
    assert state.day_start_nav == q(Decimal("0"))
    assert state.peak_nav == q(Decimal("0"))
    assert state.last_intent_at is None


# --- daily loss -----------------------------------------------------------


def test_daily_loss_sets_flags_and_emits_a_warning(session):
    ctx = _context(
        session,
        nav=Decimal("9500"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("10000"),
        state=ensure_risk_state(session, _vault(session)),
    )
    on_daily_loss_breached(session, ctx)
    session.commit()

    state = session.get(VaultRiskState, session.seeded["vault_id"])
    assert state.close_only is True
    assert state.close_only_reason == "daily_loss"
    assert state.requires_manual_reset is False
    assert state.state_version == 1
    assert state.close_only_since is not None

    events = _events(session, "runtime.risk.daily_loss")
    assert len(events) == 1
    event = events[0]
    assert event.severity == "warning"
    assert event.deployment_id == session.seeded["deployment_id"]
    assert event.transition_to == "daily_loss"
    assert event.payload["nav"] == qs(Decimal("9500"))
    assert event.payload["day_start_nav"] == qs(Decimal("10000"))


def test_daily_loss_re_entry_is_idempotent(session):
    ctx = _context(
        session,
        nav=Decimal("9500"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("10000"),
        state=ensure_risk_state(session, _vault(session)),
    )
    on_daily_loss_breached(session, ctx)
    on_daily_loss_breached(session, ctx)
    session.commit()

    state = session.get(VaultRiskState, session.seeded["vault_id"])
    assert state.state_version == 1  # bumped once, not twice
    assert len(_events(session, "runtime.risk.daily_loss")) == 1


# --- drawdown -------------------------------------------------------------


def test_drawdown_requires_manual_reset_and_is_critical(session):
    ctx = _context(
        session,
        nav=Decimal("7000"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("12000"),
        state=ensure_risk_state(session, _vault(session)),
    )
    on_drawdown_breached(session, ctx)
    session.commit()

    state = session.get(VaultRiskState, session.seeded["vault_id"])
    assert state.close_only is True
    assert state.close_only_reason == "drawdown"
    assert state.requires_manual_reset is True

    events = _events(session, "runtime.risk.drawdown")
    assert len(events) == 1
    assert events[0].severity == "critical"
    assert events[0].payload["peak_nav"] == qs(Decimal("12000"))


# --- day roll -------------------------------------------------------------


def test_roll_clears_daily_loss_and_resets_the_day(session):
    state = ensure_risk_state(session, _vault(session))
    ctx = _context(
        session,
        nav=Decimal("9500"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("10000"),
        state=state,
    )
    on_daily_loss_breached(session, ctx)
    session.commit()

    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    version_before = state.state_version
    roll_risk_day(session, state, q(Decimal("9600")), tomorrow)
    session.commit()

    assert state.close_only is False
    assert state.close_only_reason == ""
    assert state.day_boundary_date == tomorrow.date().isoformat()
    assert state.day_start_nav == q(Decimal("9600"))
    assert state.state_version == version_before + 1


def test_roll_does_not_clear_a_drawdown_lock(session):
    state = ensure_risk_state(session, _vault(session))
    ctx = _context(
        session,
        nav=Decimal("7000"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("12000"),
        state=state,
    )
    on_drawdown_breached(session, ctx)
    session.commit()

    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    roll_risk_day(session, state, q(Decimal("7500")), tomorrow)
    session.commit()

    # The drawdown lock survives the roll byte-for-byte in its risk posture.
    assert state.close_only is True
    assert state.close_only_reason == "drawdown"
    assert state.requires_manual_reset is True
    # The roll still advances the day anchors; peak is the max of the stored
    # peak (0 -- a breach does not persist the context peak) and the fresh nav.
    assert state.peak_nav == q(Decimal("7500"))
    assert state.day_start_nav == q(Decimal("7500"))


def test_roll_same_day_is_a_noop(session):
    state = ensure_risk_state(session, _vault(session))
    now = datetime.now(timezone.utc)
    roll_risk_day(session, state, q(Decimal("10000")), now)
    session.commit()
    version_after_first = state.state_version

    roll_risk_day(session, state, q(Decimal("11000")), now)
    session.commit()
    assert state.state_version == version_after_first
    assert state.day_start_nav == q(Decimal("10000"))  # not moved by the noop


def test_roll_tracks_the_peak(session):
    state = ensure_risk_state(session, _vault(session))
    day_one = datetime(2026, 1, 1, tzinfo=timezone.utc)
    roll_risk_day(session, state, q(Decimal("10000")), day_one)
    day_two = datetime(2026, 1, 2, tzinfo=timezone.utc)
    roll_risk_day(session, state, q(Decimal("13000")), day_two)
    day_three = datetime(2026, 1, 3, tzinfo=timezone.utc)
    roll_risk_day(session, state, q(Decimal("11000")), day_three)
    session.commit()
    assert state.peak_nav == q(Decimal("13000"))


# --- precedence -----------------------------------------------------------


def test_daily_loss_never_downgrades_a_drawdown_lock(session):
    state = ensure_risk_state(session, _vault(session))
    drawdown_ctx = _context(
        session,
        nav=Decimal("7000"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("12000"),
        state=state,
    )
    on_drawdown_breached(session, drawdown_ctx)
    session.commit()
    version_before = state.state_version

    loss_ctx = _context(
        session,
        nav=Decimal("9500"),
        day_start_nav=Decimal("10000"),
        peak_nav=Decimal("12000"),
        state=state,
    )
    on_daily_loss_breached(session, loss_ctx)
    session.commit()

    assert state.close_only_reason == "drawdown"
    assert state.requires_manual_reset is True
    assert state.state_version == version_before  # no downgrade, no bump
    assert len(_events(session, "runtime.risk.daily_loss")) == 0


def test_drawdown_upgrades_a_daily_loss_lock(session):
    state = ensure_risk_state(session, _vault(session))
    on_daily_loss_breached(
        session,
        _context(
            session, nav=Decimal("9500"), day_start_nav=Decimal("10000"),
            peak_nav=Decimal("12000"), state=state,
        ),
    )
    session.commit()

    on_drawdown_breached(
        session,
        _context(
            session, nav=Decimal("7000"), day_start_nav=Decimal("10000"),
            peak_nav=Decimal("12000"), state=state,
        ),
    )
    session.commit()

    assert state.close_only_reason == "drawdown"
    assert state.requires_manual_reset is True
    assert state.state_version == 2


# --- pause ----------------------------------------------------------------


def test_pause_sets_the_flag_and_emits(session):
    state = ensure_risk_state(session, _vault(session))
    enter_close_only(
        session,
        state,
        reason="paused",
        requires_manual_reset=False,
        agent_id=session.seeded["agent_id"],
        deployment_id=session.seeded["deployment_id"],
    )
    session.commit()
    assert state.close_only is True
    assert state.close_only_reason == "paused"
    assert len(_events(session, "runtime.risk.paused")) == 1


# --- disconnect -----------------------------------------------------------


def _seed_orders_and_positions(session):
    seeded = session.seeded
    intent = TradeIntent(
        agent_id=seeded["agent_id"],
        agent_version_id=seeded["version_id"],
        deployment_id=seeded["deployment_id"],
        vault_id=seeded["vault_id"],
        client_intent_id="disc-intent",
        idempotency_key="disc-intent",
        market="BTC-PERP",
        side="long",
    )
    session.add(intent)
    session.flush()

    def _order(status: str, client_order_id: str) -> Order:
        return Order(
            trade_intent_id=intent.id,
            vault_id=seeded["vault_id"],
            agent_id=seeded["agent_id"],
            execution_mode="restricted_live",
            market="BTC-PERP",
            side="long",
            action="open",
            order_type="market",
            client_order_id=client_order_id,
            quantity=Decimal("1"),
            remaining_quantity=Decimal("1"),
            status=status,
        )

    pending = _order("pending", "o-pending")
    submitted = _order("submitted", "o-submitted")
    partial = _order("partially_filled", "o-partial")
    filled = _order("filled", "o-filled")  # terminal: must be untouched
    session.add_all([pending, submitted, partial, filled])

    session.add_all(
        [
            Position(
                vault_id=seeded["vault_id"], agent_id=seeded["agent_id"],
                market="BTC-PERP", side="long", quantity=Decimal("0.5"),
                entry_price=Decimal("60000"), status="open",
            ),
            Position(
                vault_id=seeded["vault_id"], agent_id=seeded["agent_id"],
                market="ETH-PERP", side="short", quantity=Decimal("2"),
                entry_price=Decimal("3000"), status="open",
            ),
        ]
    )
    session.commit()
    return {
        "pending": pending.id,
        "submitted": submitted.id,
        "partial": partial.id,
        "filled": filled.id,
    }


def _position_snapshot(session):
    session.expire_all()
    rows = session.exec(select(Position).order_by(Position.id)).all()
    return [row.model_dump() for row in rows]


def test_disconnect_cancels_non_terminal_orders_and_locks(session):
    ids = _seed_orders_and_positions(session)
    deployment = session.get(AgentDeployment, session.seeded["deployment_id"])

    on_runtime_disconnected(session, deployment)
    session.commit()
    session.expire_all()

    assert session.get(Order, ids["pending"]).status == "cancelled"
    assert session.get(Order, ids["submitted"]).status == "cancelled"
    assert session.get(Order, ids["partial"]).status == "cancelled"
    # The terminal order is a historical fact and must not be rewritten.
    assert session.get(Order, ids["filled"]).status == "filled"

    state = session.get(VaultRiskState, session.seeded["vault_id"])
    assert state.close_only is True
    assert state.close_only_reason == "disconnected"
    assert len(_events(session, "runtime.risk.disconnected")) == 1


def test_disconnect_preserves_positions_byte_for_byte(session):
    _seed_orders_and_positions(session)
    before = _position_snapshot(session)

    deployment = session.get(AgentDeployment, session.seeded["deployment_id"])
    on_runtime_disconnected(session, deployment)
    session.commit()

    after = _position_snapshot(session)
    assert after == before


# --- manual clear ---------------------------------------------------------


def test_owner_can_clear_a_drawdown_lock(session):
    state = ensure_risk_state(session, _vault(session))
    on_drawdown_breached(
        session,
        _context(
            session, nav=Decimal("7000"), day_start_nav=Decimal("10000"),
            peak_nav=Decimal("12000"), state=state,
        ),
    )
    session.commit()
    version_before = state.state_version

    clear_close_only(session, state, actor=OWNER)
    session.commit()

    assert state.close_only is False
    assert state.close_only_reason == ""
    assert state.requires_manual_reset is False
    assert state.close_only_since is None
    assert state.state_version == version_before + 1


def test_stranger_cannot_clear_a_lock(session):
    state = ensure_risk_state(session, _vault(session))
    on_drawdown_breached(
        session,
        _context(
            session, nav=Decimal("7000"), day_start_nav=Decimal("10000"),
            peak_nav=Decimal("12000"), state=state,
        ),
    )
    session.commit()
    version_before = state.state_version

    with pytest.raises(PermissionError):
        clear_close_only(session, state, actor=STRANGER)
    session.rollback()

    state = session.get(VaultRiskState, session.seeded["vault_id"])
    assert state.close_only is True
    assert state.close_only_reason == "drawdown"
    assert state.requires_manual_reset is True
    assert state.state_version == version_before


def test_a_backward_clock_cannot_rewind_the_day_or_lift_a_daily_loss_stop(session):
    """A clock skew across a boundary must not re-anchor NAV or clear the stop."""
    from datetime import datetime, timezone
    subject = _vault(session)
    state = ensure_risk_state(session, subject)
    later = datetime(2026, 7, 24, 0, 5, tzinfo=timezone.utc)
    earlier = datetime(2026, 7, 23, 23, 55, tzinfo=timezone.utc)
    roll_risk_day(session, state, Decimal("1000"), later)
    on_daily_loss_breached_state = state
    enter_close_only(
        session, state, reason="daily_loss", requires_manual_reset=False,
        agent_id=1, deployment_id=1,
    )
    anchored = q(state.day_start_nav)
    version = state.state_version
    roll_risk_day(session, state, Decimal("5"), earlier)
    assert state.close_only is True
    assert state.close_only_reason == "daily_loss"
    assert q(state.day_start_nav) == anchored
    assert state.state_version == version
