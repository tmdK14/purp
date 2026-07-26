"""Phase 3 order and fill lifecycle store."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, localcontext
from itertools import count, permutations

import pytest
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.v1.errors import ErrorCode, V1Error
from app.v1.models import Fill, Order, TradeIntent
from app.v1.money import add, div, q
from app.v1.orders import (
    ORDER_STATUSES,
    OVERFILL_CODE,
    TERMINAL_STATUSES,
    create_order,
    record_fill,
    transition,
)


AT = datetime(2024, 1, 1, tzinfo=timezone.utc)


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as open_session:
        yield open_session


def intent(session: Session, **overrides) -> TradeIntent:
    values = {
        "agent_id": 1, "agent_version_id": 1, "deployment_id": 1, "vault_id": 1,
        "client_intent_id": "c1", "idempotency_key": "k1", "market": "BTC-PERP",
        "action": "open", "side": "long", "order_type": "market",
        "requested_quantity": q(Decimal("10")), "requested_notional": q(Decimal("1000")),
    }
    values.update(overrides)
    row = TradeIntent(**values)
    session.add(row)
    session.flush()
    return row


def order(session: Session, **overrides) -> Order:
    source = overrides.pop("intent", None) or intent(session)
    return create_order(session, intent=source, venue=overrides.pop("venue", "hyperliquid"),
                        **overrides)


# --- constants ------------------------------------------------------------


def test_statuses_match_the_database_check_constraint():
    assert ORDER_STATUSES == (
        "pending", "submitted", "partially_filled", "filled",
        "cancelled", "rejected", "failed", "expired",
    )
    assert TERMINAL_STATUSES == frozenset(
        {"filled", "cancelled", "rejected", "failed", "expired"}
    )


# --- create_order ---------------------------------------------------------


def test_create_order_copies_the_intent_and_starts_pending():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as open_session:
        source = intent(open_session)
        created = create_order(open_session, intent=source, venue="hyperliquid")
        assert created.id is not None
        assert created.trade_intent_id == source.id
        assert created.vault_id == source.vault_id
        assert created.agent_id == source.agent_id
        assert created.market == "BTC-PERP"
        assert created.side == "long"
        assert created.action == "open"
        assert created.order_type == "market"
        assert created.venue == "hyperliquid"
        assert created.execution_mode == "paper"
        assert created.status == "pending"
        assert created.quantity == q(Decimal("10"))
        assert created.remaining_quantity == q(Decimal("10"))
        assert created.filled_quantity == q(Decimal("0"))


def test_create_order_defaults_to_paper_execution_mode(session):
    assert order(session).execution_mode == "paper"


def test_create_order_rejects_an_execution_mode_outside_the_simulated_pair(session):
    with pytest.raises(V1Error) as raised:
        order(session, execution_mode="live")
    assert raised.value.code == ErrorCode.VALIDATION_ERROR


def test_create_order_rejects_a_shadow_order_with_no_venue(session):
    """The venue names the book being shadowed; a shadow without one is untraceable."""
    with pytest.raises(V1Error):
        order(session, execution_mode="shadow", venue="")


def test_create_order_accepts_a_shadow_order_that_names_its_venue(session):
    created = order(session, execution_mode="shadow", venue="hyperliquid")
    assert created.execution_mode == "shadow"


def test_create_order_rejects_an_unknown_field_rather_than_dropping_it(session):
    with pytest.raises(V1Error) as raised:
        order(session, quantitiy=Decimal("1"))
    assert "quantitiy" in raised.value.details["fields"]


def test_create_order_rejects_a_phase_two_side(session):
    with pytest.raises(V1Error):
        order(session, side="buy")


def test_create_order_rejects_a_phase_two_action(session):
    """``buy``/``sell`` are Phase 2 spellings; an action names the position move."""
    with pytest.raises(V1Error) as raised:
        order(session, action="buy")
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.details["action"] == "buy"


def test_create_order_rejects_a_time_in_force_outside_the_whitelist(session):
    with pytest.raises(V1Error) as raised:
        order(session, time_in_force="whenever")
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.details["time_in_force"] == "whenever"


def test_create_order_rejects_a_status_outside_the_check_constraint(session):
    with pytest.raises(V1Error) as raised:
        order(session, status="settled")
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.details["status"] == "settled"


def test_create_order_rejects_a_negative_quantity(session):
    with pytest.raises(V1Error) as raised:
        order(session, quantity=Decimal("-5"))
    assert raised.value.code == ErrorCode.VALIDATION_ERROR


def test_create_order_rejects_a_null_quantity_as_a_typed_error(session):
    """``None`` is a caller mistake, not a crash: it must not escape untyped."""
    with pytest.raises(V1Error) as raised:
        order(session, quantity=None)
    assert raised.value.status_code == 409
    assert raised.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("trade_intent_id", 1),
        ("vault_id", 1),
        ("agent_id", 1),
        ("filled_quantity", Decimal("1")),
        ("remaining_quantity", Decimal("2")),
        ("fees_paid", Decimal("0.5")),
        ("sequence", 3),
        ("updated_at", AT),
    ],
)
def test_create_order_honours_a_field_it_also_derives_itself(session, field, value):
    """These eight are real ``Order`` fields the whitelist already accepts.

    Each one used to reach the constructor twice and raise a bare ``TypeError``
    -- behind an endpoint a 500 rather than this module's typed 409. The
    override channel either honours a whitelisted field or refuses it; it may
    not crash.
    """
    created = order(session, **{field: value})
    assert getattr(created, field) == value


def test_create_order_rejects_an_unpersisted_intent(session):
    with pytest.raises(V1Error):
        create_order(session, intent=TradeIntent(
            agent_id=1, agent_version_id=1, deployment_id=1, vault_id=1,
            client_intent_id="c", idempotency_key="k", market="BTC-PERP", side="long",
        ), venue="hyperliquid")


def test_create_order_overrides_win_over_the_intent(session):
    created = order(session, quantity=Decimal("3"), order_type="limit",
                    limit_price=Decimal("99.5"))
    assert created.quantity == q(Decimal("3"))
    assert created.remaining_quantity == q(Decimal("3"))
    assert created.order_type == "limit"
    assert created.limit_price == q(Decimal("99.5"))


# --- transition -----------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("pending", "submitted"),
        ("pending", "cancelled"),
        ("pending", "rejected"),
        ("pending", "failed"),
        ("pending", "expired"),
        ("submitted", "partially_filled"),
        ("submitted", "filled"),
        ("submitted", "cancelled"),
        ("submitted", "rejected"),
        ("submitted", "failed"),
        ("submitted", "expired"),
        ("partially_filled", "filled"),
        ("partially_filled", "cancelled"),
        ("partially_filled", "failed"),
        ("partially_filled", "expired"),
    ],
)
def test_every_legal_transition_is_accepted(session, start, target):
    subject = order(session, status=start)
    transition(session, subject, target)
    assert subject.status == target


def test_transition_to_submitted_stamps_submitted_at(session):
    subject = order(session)
    assert subject.submitted_at is None
    transition(session, subject, "submitted")
    assert subject.submitted_at is not None


@pytest.mark.parametrize("target", sorted(TERMINAL_STATUSES - {"filled"}))
def test_reaching_a_terminal_status_stamps_completed_at(session, target):
    subject = order(session)
    transition(session, subject, target)
    assert subject.completed_at is not None


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("pending", "filled"),
        ("pending", "partially_filled"),
        ("partially_filled", "submitted"),
        ("partially_filled", "rejected"),
        ("submitted", "pending"),
    ],
)
def test_an_illegal_transition_is_refused(session, start, target):
    subject = order(session, status=start)
    with pytest.raises(V1Error) as raised:
        transition(session, subject, target)
    assert raised.value.status_code == 409
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert subject.status == start


@pytest.mark.parametrize("start", sorted(TERMINAL_STATUSES))
@pytest.mark.parametrize("target", ["pending", "submitted", "partially_filled", "cancelled"])
def test_no_edit_escapes_a_terminal_status(session, start, target):
    if start == target:
        pytest.skip("re-asserting the same status is the documented no-op, not an escape")
    subject = order(session, status=start)
    with pytest.raises(V1Error) as raised:
        transition(session, subject, target)
    assert raised.value.status_code == 409
    assert subject.status == start


def test_re_asserting_the_current_status_is_a_no_op_even_when_terminal(session):
    """Idempotent replay of a status report must not become an error."""
    subject = order(session, status="filled", completed_at=None)
    transition(session, subject, "filled")
    assert subject.status == "filled"
    assert subject.completed_at is None


def test_transition_rejects_a_status_the_module_does_not_know(session):
    """The refusal comes from ``ORDER_STATUSES``, not from the database.

    Nothing is flushed here, so ``ck_order_status`` is never consulted; the
    point is that the unknown status is refused *before* it could ever reach
    the constraint. The two are kept in step by
    ``test_statuses_match_the_database_check_constraint``.
    """
    subject = order(session)
    with pytest.raises(V1Error) as raised:
        transition(session, subject, "settled")
    assert raised.value.details["status"] == "settled"


# --- record_fill ----------------------------------------------------------


def fill(session, subject, *, venue_fill_id="f1", quantity="4", price="100", fee="0.25",
         is_maker=False, sequence=1, filled_at=AT):
    """Record a fill with defaults this suite's database can store exactly.

    An order's totals are derived by summing its persisted ``fills`` rows, so
    every default here (and every override in the tests below, unless the test
    is about precision) is a dyadic rational: ``Numeric(38, 18)`` round-trips
    through a float on SQLite, so ``0.2`` would come back ``0.200000000000000011``
    and an assertion on the sum would be measuring the harness rather than the
    arithmetic. Production is PostgreSQL, where the round-trip is exact.
    """
    return record_fill(
        session, subject, venue_fill_id=venue_fill_id, quantity=Decimal(quantity),
        price=Decimal(price), fee=Decimal(fee), is_maker=is_maker,
        filled_at=filled_at, sequence=sequence,
    )


def fills_of(session, subject) -> list[Fill]:
    return list(session.exec(select(Fill).where(Fill.order_id == subject.id)))


def summed_fills(session, subject) -> tuple[Decimal, Decimal, Decimal]:
    """(quantity, fee, notional) read straight out of the ``fills`` rows.

    Deliberately a column read, exactly as the store does it: an entity read is
    served out of the session's weak identity map for whichever rows survive
    garbage collection and re-read for the rest, which on SQLite would mix
    exact and round-tripped values.
    """
    rows = session.exec(
        select(Fill.quantity, Fill.fee, Fill.notional).where(Fill.order_id == subject.id)
    ).all()
    quantity, fee, notional = q(Decimal(0)), q(Decimal(0)), q(Decimal(0))
    for row in rows:
        quantity = add(quantity, row.quantity)
        fee = add(fee, row.fee)
        notional = add(notional, row.notional)
    return q(quantity), q(fee), q(notional)


def test_record_fill_persists_the_fill_row(session):
    subject = order(session)
    recorded = fill(session, subject, quantity="4", price="100", fee="0.2", is_maker=True)
    assert recorded is not None
    assert recorded.id is not None
    assert recorded.order_id == subject.id
    assert recorded.venue_fill_id == "f1"
    assert recorded.quantity == q(Decimal("4"))
    assert recorded.price == q(Decimal("100"))
    assert recorded.notional == q(Decimal("400"))
    assert recorded.fee == q(Decimal("0.2"))
    assert recorded.is_maker is True
    assert recorded.sequence == 1
    assert recorded.filled_at == AT


def test_a_partial_fill_updates_the_quantities_and_the_status(session):
    subject = order(session)                      # quantity 10
    fill(session, subject, quantity="4")
    assert subject.filled_quantity == q(Decimal("4"))
    assert subject.remaining_quantity == q(Decimal("6"))
    assert subject.status == "partially_filled"
    assert subject.completed_at is None
    assert subject.fees_paid == q(Decimal("0.25"))
    assert subject.average_fill_price == q(Decimal("100"))


def test_a_fill_that_completes_the_quantity_flips_to_filled_and_stamps_completed_at(session):
    subject = order(session)
    fill(session, subject, quantity="10")
    assert subject.remaining_quantity == q(Decimal("0"))
    assert subject.status == "filled"
    assert subject.completed_at is not None


def test_average_fill_price_is_quantity_weighted_across_fills(session):
    subject = order(session)
    fill(session, subject, venue_fill_id="f1", quantity="2", price="100", sequence=1)
    fill(session, subject, venue_fill_id="f2", quantity="6", price="120", sequence=2)
    # (2 * 100 + 6 * 120) / 8
    assert subject.average_fill_price == q(Decimal("115"))
    assert subject.fees_paid == q(Decimal("0.5"))


def test_the_sequence_high_water_mark_only_ever_rises(session):
    subject = order(session)
    fill(session, subject, venue_fill_id="f1", quantity="1", sequence=7)
    assert subject.sequence == 7
    fill(session, subject, venue_fill_id="f2", quantity="1", sequence=3)
    assert subject.sequence == 7


@pytest.mark.parametrize(
    "bad",
    [{"quantity": "0"}, {"quantity": "-1"}, {"price": "0"}, {"price": "-5"},
     {"fee": "-0.01"}, {"venue_fill_id": ""}, {"sequence": -1}],
)
def test_record_fill_rejects_a_malformed_fill(session, bad):
    subject = order(session)
    with pytest.raises(V1Error):
        fill(session, subject, **bad)
    assert fills_of(session, subject) == []


# --- duplicate delivery ---------------------------------------------------


def test_a_duplicate_venue_fill_id_is_an_idempotent_no_op(session):
    subject = order(session)
    first = fill(session, subject, venue_fill_id="f1", quantity="4")
    assert first is not None
    second = fill(session, subject, venue_fill_id="f1", quantity="4")
    assert second is None
    assert subject.filled_quantity == q(Decimal("4"))
    assert subject.remaining_quantity == q(Decimal("6"))
    assert subject.fees_paid == q(Decimal("0.25"))
    assert len(fills_of(session, subject)) == 1


def test_a_venue_fill_id_is_only_unique_within_one_order(session):
    first_order = order(session)
    second_order = order(session, intent=intent(session, client_intent_id="c2",
                                                idempotency_key="k2"))
    assert fill(session, first_order, venue_fill_id="f1") is not None
    assert fill(session, second_order, venue_fill_id="f1") is not None


def test_a_redelivered_completing_fill_does_not_double_count(session):
    subject = order(session)
    fill(session, subject, venue_fill_id="f1", quantity="10")
    assert subject.status == "filled"
    assert fill(session, subject, venue_fill_id="f1", quantity="10") is None
    assert subject.filled_quantity == q(Decimal("10"))
    assert subject.fees_paid == q(Decimal("0.25"))


# --- out-of-order delivery ------------------------------------------------


def test_a_late_lower_sequence_fill_updates_quantities_without_regressing_status(session):
    """The interaction the three rules have to agree on.

    ``f2`` completes the order, so it is ``filled``. ``f1`` then arrives behind
    the high-water mark: it is a genuine new fill, so its quantity and fee must
    land, but the order is terminal and its status must not move back.
    """
    subject = order(session, quantity=Decimal("10"))
    fill(session, subject, venue_fill_id="f2", quantity="10", price="100", sequence=2)
    assert subject.status == "filled"
    completed = subject.completed_at
    fill(session, subject, venue_fill_id="f1", quantity="1", price="90", fee="0.125",
         sequence=1)
    assert subject.status == "filled"
    assert subject.completed_at == completed
    assert subject.filled_quantity == q(Decimal("11"))
    assert subject.fees_paid == q(Decimal("0.375"))
    assert subject.sequence == 2


def test_a_fill_never_regresses_a_status_reached_by_transition(session):
    """A venue can report an order complete before its last fill arrives."""
    subject = order(session, status="submitted")
    transition(session, subject, "filled")
    completed = subject.completed_at
    assert fill(session, subject, quantity="4", sequence=1) is not None
    assert subject.status == "filled"
    assert subject.completed_at == completed
    assert subject.filled_quantity == q(Decimal("4"))


@pytest.mark.parametrize("start", sorted(TERMINAL_STATUSES - {"filled"}))
def test_a_fill_against_a_terminal_order_is_recorded_not_discarded(session, start):
    """A fill is money that moved; refusing to store it does not un-move it."""
    subject = order(session, status=start)
    recorded = fill(session, subject, quantity="4")
    assert recorded is not None
    assert len(fills_of(session, subject)) == 1
    assert subject.status == start
    assert subject.filled_quantity == q(Decimal("4"))


def test_a_cancel_racing_a_fill_keeps_the_fill_and_the_cancellation(session):
    """The normal venue race: cancel wins the status, the fill still happened.

    Discarding the late fill would leave the quantity and the fee unrecorded
    anywhere, so the vault would owe a fee that no row explains.
    """
    subject = order(session, quantity=Decimal("10"))
    fill(session, subject, venue_fill_id="f1", quantity="4", price="100", fee="0.25",
         sequence=1)
    transition(session, subject, "cancelled")
    completed = subject.completed_at

    late = fill(session, subject, venue_fill_id="f2", quantity="2", price="100",
                fee="0.125", sequence=2)

    assert late is not None
    assert len(fills_of(session, subject)) == 2
    assert subject.status == "cancelled"
    assert subject.completed_at == completed
    assert subject.filled_quantity == q(Decimal("6"))
    assert subject.remaining_quantity == q(Decimal("4"))
    assert subject.fees_paid == q(Decimal("0.375"))


# --- overfill -------------------------------------------------------------


def test_an_overfill_is_recorded_and_made_visible_to_the_caller(session):
    """A venue restating a fill under a new id must not pass silently.

    Position accounting wired on top of these rows would otherwise open a
    multiple of the requested size with nothing having complained.
    """
    subject = order(session, quantity=Decimal("10"))
    fill(session, subject, venue_fill_id="f1", quantity="10", price="100", sequence=1)
    assert subject.status == "filled"
    assert subject.rejection_code == ""

    fill(session, subject, venue_fill_id="f2", quantity="10", price="100", sequence=2)

    assert subject.filled_quantity == q(Decimal("20"))
    assert subject.remaining_quantity == q(Decimal("0"))
    assert subject.status == "filled"
    assert subject.rejection_code == OVERFILL_CODE


def test_a_notional_only_order_is_not_reported_as_an_overfill(session):
    """Quantity 0 means "not yet sized"; every fill would otherwise exceed it."""
    subject = order(session, quantity=Decimal("0"))
    fill(session, subject, quantity="4")
    assert subject.rejection_code == ""


def test_a_fill_advances_a_pending_order(session):
    subject = order(session, status="pending")
    fill(session, subject, quantity="4")
    assert subject.status == "partially_filled"


def test_a_notional_only_order_is_never_completed_by_remaining_quantity(session):
    """Quantity 0 means "not yet sized", not "already complete"."""
    subject = order(session, quantity=Decimal("0"))
    fill(session, subject, quantity="4")
    assert subject.status == "partially_filled"
    assert subject.completed_at is None
    assert subject.remaining_quantity == q(Decimal("0"))


# --- order independence and concurrent writers ----------------------------


# A fill set chosen because a recursive fold over the previous *quantized*
# average is order-dependent on it: the quantities total 7, so every
# intermediate average is a repeating decimal that gets re-rounded at 18 dp on
# the way into the next one. Every stored value is dyadic so the harness's
# ``Numeric`` round-trip cannot contribute to the difference. Exact VWAP is
# (1*100.5 + 2*101.25 + 4*97.625) / 7 = 693.5 / 7.
_PERMUTED_FILLS = (
    ("a", "1", "100.5", "0.25"),
    ("b", "2", "101.25", "0.125"),
    ("c", "4", "97.625", "0.0625"),
)
_PERMUTED_VWAP = Decimal("99.071428571428571429")


def test_the_aggregates_do_not_depend_on_the_order_the_fills_arrive_in(session):
    """Replaying a batch in another order must reproduce the same order row.

    A reconciliation job recomputing VWAP from the ``fills`` rows has to agree
    with the stored ``average_fill_price``, so the stored value has to be the
    exact quantity-weighted mean of those rows rather than a fold that
    re-rounds its own previous output once per fill.
    """
    outcomes = set()
    for index, arrangement in enumerate(permutations(_PERMUTED_FILLS)):
        subject = order(
            session,
            intent=intent(session, client_intent_id=f"cp{index}",
                          idempotency_key=f"kp{index}"),
            quantity=Decimal("7"),
        )
        for sequence, (tag, quantity, price, fee) in enumerate(arrangement, start=1):
            fill(session, subject, venue_fill_id=tag, quantity=quantity, price=price,
                 fee=fee, sequence=sequence)
        outcomes.add(
            (subject.average_fill_price, subject.filled_quantity, subject.fees_paid)
        )

    assert len(outcomes) == 1
    assert outcomes == {
        (q(_PERMUTED_VWAP), q(Decimal("7")), q(Decimal("0.4375")))
    }


def test_two_interleaved_writers_leave_the_order_agreeing_with_its_fills(tmp_path):
    """Neither writer may fold its fill into a snapshot the other has moved on.

    ``with_for_update`` is a no-op on SQLite, so this cannot demonstrate the
    PostgreSQL row lock. What it does demonstrate is the property the lock
    exists to protect: the order's aggregates are whatever its ``fills`` rows
    say, never one writer's private running total. Fees are binary-exact so
    the SQLite ``Numeric`` round-trip cannot muddy the comparison.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'orders.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as setup:
        order_id = order(setup, quantity=Decimal("10")).id
        setup.commit()

    with Session(engine) as left, Session(engine) as right:
        # Both writers load the same snapshot before either has written.
        left_order = left.get(Order, order_id)
        right_order = right.get(Order, order_id)
        fill(left, left_order, venue_fill_id="L", quantity="4", price="100", fee="0.25",
             sequence=1)
        left.commit()
        fill(right, right_order, venue_fill_id="R", quantity="6", price="100", fee="0.25",
             sequence=2)
        right.commit()

    with Session(engine) as check:
        final = check.get(Order, order_id)
        assert len(fills_of(check, final)) == 2
        quantity, fees, _notional = summed_fills(check, final)

        assert final.filled_quantity == quantity == q(Decimal("10"))
        assert final.fees_paid == fees == q(Decimal("0.5"))
        assert final.remaining_quantity == q(Decimal("0"))
        assert final.average_fill_price == q(Decimal("100"))
        assert final.status == "filled"


# --- precision ------------------------------------------------------------


def test_a_float_can_never_enter_a_fill(session):
    subject = order(session)
    with pytest.raises((V1Error, ValueError)):
        record_fill(session, subject, venue_fill_id="f1", quantity=4.0,
                    price=Decimal("100"), fee=Decimal("0"), is_maker=False,
                    filled_at=AT, sequence=1)
    assert fills_of(session, subject) == []


def test_running_totals_are_independent_of_the_ambient_decimal_context(session):
    """A caller's narrowed context must not change a recorded average price."""
    counter = count()

    def compute():
        tag = str(next(counter))
        subject = order(
            session,
            intent=intent(session, client_intent_id=f"c{tag}", idempotency_key=f"k{tag}"),
            quantity=Decimal("10"),
        )
        fill(session, subject, venue_fill_id="a", quantity="3",
             price="99.777777777777777777", fee="0.012345678912345678", sequence=1)
        fill(session, subject, venue_fill_id="b", quantity="7",
             price="101.333333333333333333", fee="0.012345678912345678", sequence=2)
        return subject

    first = compute()
    baseline = (first.average_fill_price, first.fees_paid, first.remaining_quantity)

    # Pinned against the ``fills`` rows rather than against literals. These
    # prices are deliberately not representable in binary and this suite's
    # SQLite ``Numeric(38, 18)`` columns round-trip through a float, so a
    # literal would be asserting the harness's storage error rather than the
    # arithmetic. Agreeing with a VWAP recomputed from the persisted fills is
    # both the property a reconciliation job needs and true on either database.
    quantity, fees, notional = summed_fills(session, first)
    assert baseline[0] == q(div(notional, quantity))
    assert baseline[1] == q(fees)
    assert baseline[2] == q(Decimal("0"))

    for precision in (15, 16, 50):
        with localcontext() as context:
            context.prec = precision
            repeated = compute()
            assert (repeated.average_fill_price, repeated.fees_paid,
                    repeated.remaining_quantity) == baseline
