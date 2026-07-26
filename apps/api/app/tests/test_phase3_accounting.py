"""Fixed-precision position accounting: entry, PnL, fees and lifecycle."""
from datetime import datetime, timezone
from decimal import Decimal, localcontext

import pytest

from app.v1.accounting import (
    PositionDelta,
    apply_delta,
    apply_fill,
    apply_funding,
    assert_invariants,
    mark_to_market,
    unrealized_pnl,
)
from app.v1.errors import V1Error
from app.v1.models import Position
from app.v1.money import q


OLD = datetime(2020, 1, 1, tzinfo=timezone.utc)


def position(side="long", quantity="1", entry="100", **overrides) -> Position:
    values = {
        "vault_id": 1, "agent_id": 1, "market": "BTC-PERP", "side": side,
        "quantity": q(Decimal(quantity)), "entry_price": q(Decimal(entry)),
        "mark_price": q(Decimal(entry)), "notional": q(Decimal(quantity) * Decimal(entry)),
        "status": "open",
    }
    values.update(overrides)
    return Position(**values)


# --- opening --------------------------------------------------------------


def test_open_long_from_no_position():
    delta = apply_fill(None, side="long", quantity=Decimal("2"), price=Decimal("100"),
                       fee=Decimal("1"))
    assert delta.quantity == q(Decimal("2"))
    assert delta.entry_price == q(Decimal("100"))
    # The opening fee is a real cost incurred now, so it realizes immediately —
    # the same treatment reduce and close give it.
    assert delta.realized_pnl == q(Decimal("-1"))
    assert delta.fees_paid == q(Decimal("1"))
    assert delta.closed is False


def test_open_short_from_no_position():
    delta = apply_fill(None, side="short", quantity=Decimal("3"), price=Decimal("50"),
                       fee=Decimal("0"))
    assert delta.quantity == q(Decimal("3"))
    assert delta.entry_price == q(Decimal("50"))
    assert delta.side == "short"


# --- increasing -----------------------------------------------------------


def test_weighted_average_entry_on_increase_long():
    delta = apply_fill(position(quantity="1", entry="100"), side="long",
                       quantity=Decimal("1"), price=Decimal("200"), fee=Decimal("0"))
    assert delta.entry_price == q(Decimal("150"))
    assert delta.quantity == q(Decimal("2"))


def test_weighted_average_entry_on_increase_short():
    delta = apply_fill(position(side="short", quantity="2", entry="100"), side="short",
                       quantity=Decimal("2"), price=Decimal("150"), fee=Decimal("0"))
    assert delta.entry_price == q(Decimal("125"))
    assert delta.quantity == q(Decimal("4"))


def test_increase_does_not_realize_pnl():
    delta = apply_fill(position(quantity="1", entry="100"), side="long",
                       quantity=Decimal("1"), price=Decimal("500"), fee=Decimal("0"))
    assert delta.realized_pnl == q(Decimal("0"))


# --- reducing -------------------------------------------------------------


def test_reduce_long_realizes_pnl_pro_rata():
    delta = apply_fill(position(quantity="2", entry="100"), side="short",
                       quantity=Decimal("1"), price=Decimal("150"), fee=Decimal("1"))
    assert delta.realized_pnl == q(Decimal("49"))     # 50 gross gain - 1 fee
    assert delta.quantity == q(Decimal("1"))
    assert delta.entry_price == q(Decimal("100"))     # a reduce never moves entry
    assert delta.closed is False


def test_reduce_short_realizes_pnl_in_the_right_direction():
    """A short profits when price falls."""
    delta = apply_fill(position(side="short", quantity="2", entry="100"), side="long",
                       quantity=Decimal("1"), price=Decimal("80"), fee=Decimal("0"))
    assert delta.realized_pnl == q(Decimal("20"))


def test_reduce_short_at_a_higher_price_is_a_loss():
    delta = apply_fill(position(side="short", quantity="2", entry="100"), side="long",
                       quantity=Decimal("1"), price=Decimal("130"), fee=Decimal("0"))
    assert delta.realized_pnl == q(Decimal("-30"))


# --- closing --------------------------------------------------------------


def test_close_long_flat_marks_the_position_closed():
    delta = apply_fill(position(quantity="2", entry="100"), side="short",
                       quantity=Decimal("2"), price=Decimal("110"), fee=Decimal("2"))
    assert delta.quantity == q(Decimal("0"))
    assert delta.closed is True
    assert delta.realized_pnl == q(Decimal("18"))     # 20 gross - 2 fee


def test_close_short_flat_marks_the_position_closed():
    delta = apply_fill(position(side="short", quantity="1", entry="100"), side="long",
                       quantity=Decimal("1"), price=Decimal("90"), fee=Decimal("0"))
    assert delta.quantity == q(Decimal("0"))
    assert delta.closed is True
    assert delta.realized_pnl == q(Decimal("10"))


# --- reversal -------------------------------------------------------------


def test_reversal_requires_explicit_opt_in():
    """Flipping long to short by overfilling a reduce must never be implicit."""
    with pytest.raises(V1Error):
        apply_fill(position(quantity="1", entry="100"), side="short",
                   quantity=Decimal("3"), price=Decimal("100"), fee=Decimal("0"))


def test_explicit_reversal_closes_then_opens_the_remainder():
    delta = apply_fill(position(quantity="1", entry="100"), side="short",
                       quantity=Decimal("3"), price=Decimal("120"), fee=Decimal("0"),
                       allow_reversal=True)
    assert delta.reversed_ is True
    assert delta.side == "short"
    assert delta.quantity == q(Decimal("2"))
    assert delta.entry_price == q(Decimal("120"))
    assert delta.realized_pnl == q(Decimal("20"))     # the closed long leg only


# --- unrealized PnL and marking ------------------------------------------


def test_unrealized_pnl_long_is_positive_above_entry():
    assert unrealized_pnl(position(quantity="2", entry="100"), Decimal("150")) == q(Decimal("100"))


def test_unrealized_pnl_short_is_positive_below_entry():
    assert unrealized_pnl(
        position(side="short", quantity="2", entry="100"), Decimal("80")
    ) == q(Decimal("40"))


def test_unrealized_pnl_of_a_closed_position_is_zero():
    assert unrealized_pnl(position(quantity="0", status="closed"), Decimal("500")) == q(Decimal("0"))


def test_mark_to_market_updates_mark_notional_and_unrealized():
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("150"))
    assert subject.mark_price == q(Decimal("150"))
    assert subject.notional == q(Decimal("300"))
    assert subject.unrealized_pnl == q(Decimal("100"))


# --- funding --------------------------------------------------------------


def test_funding_reduces_realized_pnl_when_paid():
    subject = position(quantity="1", entry="100")
    apply_funding(subject, Decimal("-0.5"))
    assert subject.funding_paid == q(Decimal("-0.5"))
    assert subject.realized_pnl == q(Decimal("-0.5"))


# --- invariants -----------------------------------------------------------


def test_invariants_reject_a_negative_quantity():
    with pytest.raises(V1Error):
        assert_invariants(position(quantity="-1"))


def test_invariants_reject_an_open_position_with_zero_quantity():
    with pytest.raises(V1Error):
        assert_invariants(position(quantity="0", status="open"))


def test_invariants_reject_a_closed_position_holding_quantity():
    with pytest.raises(V1Error):
        assert_invariants(position(quantity="1", status="closed"))


def test_invariants_reject_a_non_positive_entry_on_an_open_position():
    with pytest.raises(V1Error):
        assert_invariants(position(quantity="1", entry="0"))


def test_invariants_accept_a_well_formed_open_position():
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("100"))
    assert_invariants(subject)


# --- precision ------------------------------------------------------------


def test_weighted_average_entry_is_independent_of_the_ambient_context():
    """A caller's narrowed decimal context must not change a recorded entry.

    The fee is deliberately non-zero and 18 significant digits wide: the
    previous spelling passed ``fee=0``, and ``-0 == 0`` at every precision, so
    it could not see a negation that rounded in the caller's context.
    """
    def compute():
        return apply_fill(
            position(quantity="3", entry="99.777777777777777777"), side="long",
            quantity=Decimal("7"), price=Decimal("101.333333333333333333"),
            fee=Decimal("0.012345678912345678"),
        )

    baseline = compute()
    assert baseline.entry_price == q(Decimal("100.866666666666666666"))
    assert baseline.realized_pnl == q(Decimal("-0.012345678912345678"))
    for precision in (15, 16, 50):
        with localcontext() as context:
            context.prec = precision
            assert compute() == baseline


def test_opening_fee_negation_is_independent_of_the_ambient_context():
    """The other ``realized_pnl = -fee`` site: opening a brand-new position."""
    def compute():
        return apply_fill(
            None, side="long", quantity=Decimal("1"), price=Decimal("100"),
            fee=Decimal("0.012345678912345678"),
        ).realized_pnl

    baseline = compute()
    assert baseline == q(Decimal("-0.012345678912345678"))
    for precision in (15, 16, 50):
        with localcontext() as context:
            context.prec = precision
            assert compute() == baseline


def test_every_delta_field_is_quantized():
    delta = apply_fill(position(quantity="3", entry="99.7"), side="short",
                       quantity=Decimal("1.5"), price=Decimal("101.3"), fee=Decimal("0.07"))
    for value in (delta.quantity, delta.entry_price, delta.realized_pnl, delta.fees_paid):
        assert value.as_tuple().exponent == -18


# --- writing a delta back onto the row ------------------------------------


def snapshot(subject: Position) -> dict:
    return {
        name: getattr(subject, name)
        for name in (
            "side", "quantity", "entry_price", "mark_price", "notional",
            "realized_pnl", "fees_paid", "unrealized_pnl", "status",
            "average_exit_price", "exited_quantity",
            "opened_at", "closed_at", "updated_at",
        )
    }


def test_apply_delta_is_atomic_when_the_invariant_check_is_what_fails():
    """The mark is valid here, so the *invariant check* is the failing step.

    The other two atomicity tests fail on ``mark_price=0``, which is rejected
    on the first line of ``apply_delta`` before anything is computed -- so they
    hold even if the invariant check runs after the row has been written.
    """
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("100"))
    before = snapshot(subject)
    # Hand-built rather than produced by ``apply_fill``: a Phase 2 side gets
    # past every earlier guard and is only caught by ``_check_state``, which
    # runs once all the candidate values exist.
    delta = PositionDelta(
        side="buy", quantity=q(Decimal("1")), entry_price=q(Decimal("100")),
        realized_pnl=q(Decimal("5")), fees_paid=q(Decimal("1")),
        closed=False, reversed_=False,
    )
    with pytest.raises(V1Error, match="side"):
        apply_delta(subject, delta, mark_price=Decimal("100"))
    assert snapshot(subject) == before


def test_apply_delta_leaves_the_row_untouched_when_validation_fails():
    """A partially-written row is worse than a rejected one."""
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("100"))
    before = snapshot(subject)
    delta = apply_fill(subject, side="short", quantity=Decimal("1"),
                       price=Decimal("150"), fee=Decimal("1"))
    with pytest.raises(V1Error):
        apply_delta(subject, delta, mark_price=Decimal("0"))
    assert snapshot(subject) == before


def test_a_failed_apply_delta_can_be_retried_without_double_counting():
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("100"))
    delta = apply_fill(subject, side="short", quantity=Decimal("1"),
                       price=Decimal("150"), fee=Decimal("1"))
    with pytest.raises(V1Error):
        apply_delta(subject, delta, mark_price=Decimal("0"))
    apply_delta(subject, delta, mark_price=Decimal("150"))
    assert subject.realized_pnl == q(Decimal("49"))
    assert subject.fees_paid == q(Decimal("1"))


def test_average_exit_price_records_the_fill_price_not_the_mark():
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("100"))
    delta = apply_fill(subject, side="short", quantity=Decimal("2"),
                       price=Decimal("150"), fee=Decimal("0"))
    apply_delta(subject, delta, mark_price=Decimal("100"))
    assert subject.status == "closed"
    assert subject.average_exit_price == q(Decimal("150"))


def test_average_exit_price_is_quantity_weighted_across_closing_fills():
    subject = position(quantity="4", entry="100")
    mark_to_market(subject, Decimal("100"))
    first = apply_fill(subject, side="short", quantity=Decimal("1"),
                       price=Decimal("110"), fee=Decimal("0"))
    apply_delta(subject, first, mark_price=Decimal("110"))
    second = apply_fill(subject, side="short", quantity=Decimal("3"),
                        price=Decimal("150"), fee=Decimal("0"))
    apply_delta(subject, second, mark_price=Decimal("150"))
    # (1 * 110 + 3 * 150) / 4
    assert subject.average_exit_price == q(Decimal("140"))


def test_reopening_a_flat_row_clears_the_previous_exit():
    """The unique index per (vault, market) makes row reuse the normal path."""
    subject = position(quantity="2", entry="100", opened_at=OLD)
    mark_to_market(subject, Decimal("100"))
    apply_delta(
        subject,
        apply_fill(subject, side="short", quantity=Decimal("2"),
                   price=Decimal("150"), fee=Decimal("0")),
        mark_price=Decimal("150"),
    )
    assert subject.average_exit_price == q(Decimal("150"))
    apply_delta(
        subject,
        apply_fill(subject, side="short", quantity=Decimal("1"),
                   price=Decimal("140"), fee=Decimal("0")),
        mark_price=Decimal("140"),
    )
    assert subject.side == "short"
    assert subject.status == "open"
    assert subject.average_exit_price is None
    assert subject.closed_at is None
    assert subject.opened_at > OLD


def test_reversal_clears_the_previous_exit_and_reopens():
    subject = position(quantity="2", entry="100", opened_at=OLD)
    mark_to_market(subject, Decimal("100"))
    apply_delta(
        subject,
        apply_fill(subject, side="short", quantity=Decimal("1"),
                   price=Decimal("150"), fee=Decimal("0")),
        mark_price=Decimal("150"),
    )
    assert subject.average_exit_price == q(Decimal("150"))
    apply_delta(
        subject,
        apply_fill(subject, side="short", quantity=Decimal("3"),
                   price=Decimal("120"), fee=Decimal("0"), allow_reversal=True),
        mark_price=Decimal("120"),
    )
    assert subject.side == "short"
    assert subject.quantity == q(Decimal("2"))
    assert subject.average_exit_price is None
    assert subject.closed_at is None
    assert subject.opened_at > OLD


def test_apply_delta_rejects_a_non_positive_mark():
    subject = position(quantity="2", entry="100")
    mark_to_market(subject, Decimal("100"))
    delta = apply_fill(subject, side="short", quantity=Decimal("2"),
                       price=Decimal("150"), fee=Decimal("0"))
    with pytest.raises(V1Error):
        apply_delta(subject, delta, mark_price=Decimal("0"))


# --- the existing row's side is never trusted blindly ---------------------


def test_apply_fill_rejects_a_position_whose_side_is_not_long_or_short():
    """A row spelled 'buy' would be treated as short and invert every PnL."""
    with pytest.raises(V1Error):
        apply_fill(position(side="buy", quantity="1", entry="100"), side="short",
                   quantity=Decimal("1"), price=Decimal("150"), fee=Decimal("0"))
