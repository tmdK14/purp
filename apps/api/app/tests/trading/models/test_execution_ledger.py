"""TDD coverage for the immutable execution ledger (Plan 2, Task 5).

These tests pin the guarantees of the live execution ledger:

* **Idempotent ingest / exactly-once placement.** ``trade_id`` is unique per
  fill, ``idempotency_key`` unique per intent, and ``client_order_index`` unique
  per venue sub-account.
* **Immutability at the ORM layer.** Intents, fills, and position/balance
  snapshots are fully frozen; a venue order's lifecycle fields move but nothing
  else does; a reconciliation incident's resolution moves but its facts do not.
* **No cross-agent linkage.** A venue order can only reference its own agent's
  intent, and a fill its own agent's order -- enforced by composite foreign keys.
* **Database CHECK constraints.** environment/side/order_type/state values.
* **Exact decimals only.** Money fields round-trip as ``Decimal`` and reject
  ``float`` at construction.

The pattern is the repo standard: an in-memory SQLite engine with
``SQLModel.metadata.create_all``. SQLite enforces CHECK constraints, unique
indexes, and -- with ``PRAGMA foreign_keys=ON`` -- foreign keys, so all three
are exercised for real here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

# Importing the app models registers every referenced table in the shared
# metadata so ``create_all`` can build the ledger tables and their foreign keys.
import app.models  # noqa: F401
import app.v1.models  # noqa: F401
from app.models import StrategyAgent
from app.trading.models import (
    BalanceSnapshot,
    EffectiveRiskAuthorization,
    ImmutableRecordError,
    LiveAgent,
    OrderIntent,
    PositionSnapshot,
    ReconciliationIncident,
    RiskMandateVersion,
    VenueFill,
    VenueOrder,
)
from app.v1.models import AgentVersion


def _now() -> datetime:
    return datetime.now(timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # SQLite ignores foreign keys unless asked; the composite-FK cross-agent
    # isolation tests depend on real FK enforcement.
    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    SQLModel.metadata.create_all(engine)
    with Session(engine) as value:
        yield value


class _Fixtures:
    """Ids of the governance parent rows an intent references."""

    def __init__(
        self, live_agent_id, other_live_agent_id, version_id, mandate_id, auth_id
    ) -> None:
        self.live_agent_id = live_agent_id
        self.other_live_agent_id = other_live_agent_id
        self.version_id = version_id
        self.mandate_id = mandate_id
        self.auth_id = auth_id


def _bootstrap(session: Session) -> _Fixtures:
    """Create the strategy/agent/mandate/authorization chain two intents need."""
    sa1 = StrategyAgent(owner_address="0xabc")
    sa2 = StrategyAgent(owner_address="0xdef")
    session.add(sa1)
    session.add(sa2)
    session.commit()
    session.refresh(sa1)
    session.refresh(sa2)

    agent = LiveAgent(agent_id=sa1.id, environment="testnet", venue_account_index=11)
    other = LiveAgent(agent_id=sa2.id, environment="testnet", venue_account_index=22)
    session.add(agent)
    session.add(other)
    session.commit()
    session.refresh(agent)
    session.refresh(other)

    version = AgentVersion(agent_id=sa1.id, version_number=1, strategy_config={})
    mandate = RiskMandateVersion(
        live_agent_id=agent.id,
        version_number=1,
        permitted_markets=["BTC-USD"],
        normal_slippage_bps=Decimal("10"),
        max_emergency_slippage_bps=Decimal("50"),
    )
    session.add(version)
    session.add(mandate)
    session.commit()
    session.refresh(version)
    session.refresh(mandate)

    auth = EffectiveRiskAuthorization(
        live_agent_id=agent.id,
        mandate_version_id=mandate.id,
        authorized_at=_now(),
        idempotency_key="auth-boot",
    )
    session.add(auth)
    session.commit()
    session.refresh(auth)

    return _Fixtures(agent.id, other.id, version.id, mandate.id, auth.id)


def _make_intent(
    session: Session,
    fx: _Fixtures,
    *,
    venue_account_index: int = 11,
    client_order_index: int = 1,
    idempotency_key: str = "idem-1",
    side: str = "buy",
    order_type: str = "marketable_limit",
    environment: str = "testnet",
    quantity: Decimal = Decimal("2"),
    limit_price: Decimal = Decimal("30000"),
    commit: bool = True,
) -> OrderIntent:
    intent = OrderIntent(
        live_agent_id=fx.live_agent_id,
        venue_account_index=venue_account_index,
        strategy_version_id=fx.version_id,
        mandate_version_id=fx.mandate_id,
        effective_risk_authorization_id=fx.auth_id,
        market="BTC-USD",
        market_id=1,
        side=side,
        order_type=order_type,
        reduce_only=False,
        quantity=quantity,
        limit_price=limit_price,
        slippage_bps=Decimal("10"),
        expected_pre_position=Decimal("0"),
        max_post_position=Decimal("2"),
        client_order_index=client_order_index,
        order_expiry_ms=60000,
        idempotency_key=idempotency_key,
        correlation_id="corr-1",
        environment=environment,
    )
    session.add(intent)
    if commit:
        session.commit()
        session.refresh(intent)
    return intent


def _make_venue_order(
    session: Session,
    intent: OrderIntent,
    *,
    live_agent_id: int | None = None,
    venue_order_index: int | None = None,
    commit: bool = True,
) -> VenueOrder:
    order = VenueOrder(
        order_intent_id=intent.id,
        live_agent_id=intent.live_agent_id if live_agent_id is None else live_agent_id,
        venue_account_index=intent.venue_account_index,
        client_order_index=intent.client_order_index,
        venue_order_index=venue_order_index,
        payload_hash="ph",
    )
    session.add(order)
    if commit:
        session.commit()
        session.refresh(order)
    return order


def _make_fill(
    session: Session,
    order: VenueOrder,
    *,
    trade_id: int = 1000,
    live_agent_id: int | None = None,
    commit: bool = True,
) -> VenueFill:
    fill = VenueFill(
        venue_order_id=order.id,
        live_agent_id=order.live_agent_id if live_agent_id is None else live_agent_id,
        trade_id=trade_id,
        size=Decimal("1"),
        price=Decimal("30000"),
        fee=Decimal("1.5"),
        is_maker=False,
        sequence=1,
        filled_at=_now(),
        payload_hash="fh",
    )
    session.add(fill)
    if commit:
        session.commit()
        session.refresh(fill)
    return fill


# --------------------------------------------------------------------------- #
# Idempotency / uniqueness
# --------------------------------------------------------------------------- #
def test_duplicate_trade_id_ingested_once(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)
    order = _make_venue_order(session, intent)
    _make_fill(session, order, trade_id=5001)

    _make_fill(session, order, trade_id=5001, commit=False)
    with pytest.raises(IntegrityError):
        session.commit()


def test_client_order_index_unique_per_subaccount(session: Session) -> None:
    fx = _bootstrap(session)
    _make_intent(session, fx, venue_account_index=11, client_order_index=7,
                 idempotency_key="a")
    # Same subaccount + client_order_index collides.
    _make_intent(session, fx, venue_account_index=11, client_order_index=7,
                 idempotency_key="b", commit=False)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    # A different subaccount with the same client_order_index is fine.
    _make_intent(session, fx, venue_account_index=99, client_order_index=7,
                 idempotency_key="c")


def test_idempotency_key_unique(session: Session) -> None:
    fx = _bootstrap(session)
    _make_intent(session, fx, client_order_index=1, idempotency_key="dup")
    _make_intent(session, fx, venue_account_index=11, client_order_index=2,
                 idempotency_key="dup", commit=False)
    with pytest.raises(IntegrityError):
        session.commit()


# --------------------------------------------------------------------------- #
# Immutability
# --------------------------------------------------------------------------- #
def test_order_intent_is_immutable(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)

    intent.quantity = Decimal("999")
    with pytest.raises(ImmutableRecordError):
        session.flush()
    session.rollback()

    intent = session.get(OrderIntent, intent.id)
    session.delete(intent)
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_venue_order_state_is_mutable_but_rest_frozen(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)
    order = _make_venue_order(session, intent)

    # Whitelisted lifecycle fields transition without error.
    order.state = "ACKNOWLEDGED"
    order.cumulative_filled_qty = Decimal("1")
    order.acknowledged_at = _now()
    session.flush()
    session.commit()
    session.refresh(order)
    assert order.state == "ACKNOWLEDGED"

    # A non-whitelisted field is frozen.
    order.payload_hash = "tampered"
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_venue_fill_is_immutable(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)
    order = _make_venue_order(session, intent)
    fill = _make_fill(session, order, trade_id=1)

    fill.price = Decimal("1")
    with pytest.raises(ImmutableRecordError):
        session.flush()
    session.rollback()

    fill = session.get(VenueFill, fill.id)
    session.delete(fill)
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_position_snapshot_is_immutable(session: Session) -> None:
    fx = _bootstrap(session)
    snap = PositionSnapshot(
        live_agent_id=fx.live_agent_id,
        venue_account_index=11,
        market="BTC-USD",
        market_id=1,
        signed_size=Decimal("1"),
        avg_entry_price=Decimal("30000"),
        position_value=Decimal("30000"),
        unrealized_pnl=Decimal("0"),
        observed_at=_now(),
    )
    session.add(snap)
    session.commit()

    snap.unrealized_pnl = Decimal("100")
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_balance_snapshot_is_immutable(session: Session) -> None:
    fx = _bootstrap(session)
    snap = BalanceSnapshot(
        live_agent_id=fx.live_agent_id,
        venue_account_index=11,
        collateral=Decimal("1000"),
        available_balance=Decimal("900"),
        total_asset_value=Decimal("1000"),
        observed_at=_now(),
    )
    session.add(snap)
    session.commit()

    snap.collateral = Decimal("5")
    with pytest.raises(ImmutableRecordError):
        session.flush()


def test_reconciliation_incident_resolution_is_mutable(session: Session) -> None:
    fx = _bootstrap(session)
    incident = ReconciliationIncident(
        live_agent_id=fx.live_agent_id,
        venue_account_index=11,
        reason="POSITION_MISMATCH",
        severity="critical",
        expected_json={"size": "1"},
        observed_json={"size": "2"},
        detected_at=_now(),
    )
    session.add(incident)
    session.commit()

    # Resolution fields are whitelisted -> mutable.
    incident.resolved = True
    incident.resolution = "flattened"
    incident.resolved_at = _now()
    session.flush()
    session.commit()
    session.refresh(incident)
    assert incident.resolved is True

    # The facts are frozen.
    incident.reason = "ORDER_MISMATCH"
    with pytest.raises(ImmutableRecordError):
        session.flush()


# --------------------------------------------------------------------------- #
# Cross-agent isolation (composite FKs)
# --------------------------------------------------------------------------- #
def test_venue_order_cannot_link_across_agents(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)
    # A venue order whose live_agent_id differs from its intent's agent has no
    # matching (id, live_agent_id) row in live_order_intents -> composite FK fails.
    _make_venue_order(
        session, intent, live_agent_id=fx.other_live_agent_id, commit=False
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_venue_fill_cannot_link_across_agents(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)
    order = _make_venue_order(session, intent)
    _make_fill(
        session, order, trade_id=1, live_agent_id=fx.other_live_agent_id,
        commit=False,
    )
    with pytest.raises(IntegrityError):
        session.commit()


# --------------------------------------------------------------------------- #
# CHECK constraints
# --------------------------------------------------------------------------- #
def test_environment_check_rejects_bad_values(session: Session) -> None:
    fx = _bootstrap(session)
    for bad in ("paper", "mainnetX"):
        _make_intent(
            session, fx, idempotency_key=f"env-{bad}", environment=bad, commit=False
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_side_check_rejects_bad_value(session: Session) -> None:
    fx = _bootstrap(session)
    _make_intent(session, fx, side="long", commit=False)
    with pytest.raises(IntegrityError):
        session.commit()


def test_order_type_check_rejects_market(session: Session) -> None:
    fx = _bootstrap(session)
    _make_intent(session, fx, order_type="market", commit=False)
    with pytest.raises(IntegrityError):
        session.commit()


def test_venue_order_state_check_rejects_bad_state(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx)
    order = VenueOrder(
        order_intent_id=intent.id,
        live_agent_id=intent.live_agent_id,
        venue_account_index=intent.venue_account_index,
        client_order_index=intent.client_order_index,
        state="NOT_A_STATE",
    )
    session.add(order)
    with pytest.raises(IntegrityError):
        session.commit()


# --------------------------------------------------------------------------- #
# Exact decimals
# --------------------------------------------------------------------------- #
def test_decimal_round_trip(session: Session) -> None:
    fx = _bootstrap(session)
    intent = _make_intent(session, fx, quantity=Decimal("1.234567890123456789"))

    fetched = session.get(OrderIntent, intent.id)
    session.refresh(fetched)
    assert isinstance(fetched.quantity, Decimal)
    assert fetched.quantity == Decimal("1.234567890123456789")
    assert isinstance(fetched.limit_price, Decimal)


def test_float_into_decimal_field_rejected(session: Session) -> None:
    fx = _bootstrap(session)
    with pytest.raises((TypeError, ValueError)):
        OrderIntent(
            live_agent_id=fx.live_agent_id,
            venue_account_index=11,
            strategy_version_id=fx.version_id,
            mandate_version_id=fx.mandate_id,
            effective_risk_authorization_id=fx.auth_id,
            market="BTC-USD",
            market_id=1,
            side="buy",
            quantity=2.0,  # float: must be rejected
            limit_price=Decimal("30000"),
            slippage_bps=Decimal("10"),
            expected_pre_position=Decimal("0"),
            max_post_position=Decimal("2"),
            client_order_index=1,
            order_expiry_ms=60000,
            idempotency_key="float",
            environment="testnet",
        )
