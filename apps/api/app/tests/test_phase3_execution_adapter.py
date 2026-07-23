"""Phase 3 execution seam: the adapter interface, paper and shadow.

The property this file exists to protect is that no code path in the V1 runtime
can reach a real venue. That is checked three ways: the registry refuses every
mode outside the simulated pair, the shadow adapter cannot move anything that
feeds public performance, and the package namespace holds no live adapter.
"""
from __future__ import annotations

import importlib
import inspect
import pkgutil
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal
from itertools import count
from types import ModuleType

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import Session, SQLModel, select

from app import models as _legacy_models  # noqa: F401 - registers strategy_agents
from app.v1.errors import ErrorCode, V1Error
from app.v1.execution.interface import (
    SIMULATED_MODES,
    Balance,
    ExecutionAdapter,
    FillResult,
    OrderRequest,
    OrderResult,
    adapter_for,
)
from app.v1.execution.model import BookQuote, price_limit_order, price_market_order
from app.v1.execution.paper import PaperExecutionAdapter, fill_direction
from app.v1.execution.shadow import ShadowExecutionAdapter
from app.v1.models import Fill, Order, Position, TradeIntent, Vault
from app.v1.money import add, mul, q, sub
from app.v1.orders import EXECUTION_MODES


AT = datetime(2024, 1, 1, tzinfo=timezone.utc)

# Deep enough that one fill window absorbs every quantity used below, so a
# test that is about direction or settlement is not silently also a test about
# partial fills.
DEEP = Decimal("10000000")


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as open_session:
        yield open_session


def vault(session: Session, *, mode: str = "paper", cash: str = "100000",
          agent_id: int = 1) -> Vault:
    row = Vault(agent_id=agent_id, name=f"vault-{agent_id}", mode=mode, status="active",
                cash_balance=q(Decimal(cash)))
    session.add(row)
    session.flush()
    return row


def stored(value: Decimal) -> Decimal:
    """``value`` as this suite's SQLite ``Numeric(38, 18)`` column returns it.

    ``Numeric(38, 18)`` has no SQLite representation, so SQLAlchemy binds it
    through a float and reads it back by formatting that float to 18 decimal
    places; a price the pricing model derives through a square root therefore
    comes back a few ulps away. Production is PostgreSQL, where the round trip
    is exact and this function is the identity.

    Modelling the harness explicitly keeps these assertions exact. The
    alternative -- a tolerance -- would also accept a genuinely wrong price,
    and the whole point of asserting against ``price_market_order`` is that the
    adapter must have no pricing opinion of its own.
    """
    return q(Decimal("%.18f" % float(value)))


def utc(value: datetime) -> datetime:
    """SQLite drops the offset on a ``DateTime`` column; restore it to compare."""
    return value.replace(tzinfo=timezone.utc)


def book(bid="99", ask="101", mark="100", volume=DEEP) -> BookQuote:
    return BookQuote(
        bid=q(Decimal(bid)), ask=q(Decimal(ask)), mark=q(Decimal(mark)),
        recent_volume=q(Decimal(volume)), synthetic=False,
    )


_counter = count()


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


def seed_position(session: Session, subject: Vault, *, market="BTC-PERP", side="long",
                  quantity="5", entry="100") -> Position:
    """Write a position row directly, bypassing every adapter.

    A shadow vault never grows one of these on its own, so the "shadow touches
    no position" assertion would be vacuous without one already in the table.
    """
    row = Position(
        vault_id=subject.id, agent_id=subject.agent_id, market=market, side=side,
        quantity=q(Decimal(quantity)), entry_price=q(Decimal(entry)),
        mark_price=q(Decimal(entry)),
        notional=q(mul(Decimal(quantity), Decimal(entry))), status="open",
    )
    session.add(row)
    session.flush()
    return row


def snapshot(session: Session, model) -> list[tuple]:
    """Every column of every row of ``model``, read straight from the database.

    Columns rather than entities: an entity read is served from the session's
    weak identity map for whichever rows survive garbage collection, so a
    snapshot taken that way would compare a live Python object against itself
    and could never detect a write.
    """
    session.flush()
    columns = [getattr(model, name) for name in model.model_fields]
    return [tuple(row) for row in session.exec(select(*columns).order_by(model.id)).all()]


def request(session: Session, subject: Vault, *, quantity="10", quote=None,
            venue="", **overrides) -> OrderRequest:
    return OrderRequest(
        intent=intent(session, subject, **overrides),
        book=quote if quote is not None else book(),
        quantity=q(Decimal(quantity)),
        venue=venue,
        filled_at=AT,
    )


# --- the registry ---------------------------------------------------------


def test_a_paper_vault_gets_the_paper_adapter(session):
    """``type(...) is``, because a shadow adapter *is* a paper adapter.

    ``ShadowExecutionAdapter`` subclasses ``PaperExecutionAdapter`` to inherit
    its pricing, so ``isinstance`` here is satisfied by the one adapter that
    must never settle a paper vault's money -- a registry handing every paper
    vault a shadow adapter would have passed.
    """
    adapter = adapter_for(session, vault(session, mode="paper"))
    assert type(adapter) is PaperExecutionAdapter
    assert adapter.execution_mode == "paper"


def test_a_shadow_vault_gets_the_shadow_adapter(session):
    adapter = adapter_for(session, vault(session, mode="shadow"))
    assert type(adapter) is ShadowExecutionAdapter
    assert adapter.execution_mode == "shadow"


def test_restricted_live_is_refused(session):
    """The mode exists in the schema; no adapter exists to serve it."""
    with pytest.raises(V1Error) as raised:
        adapter_for(session, vault(session, mode="restricted_live"))
    assert raised.value.status_code == 409
    assert raised.value.code == ErrorCode.EXECUTION_DISABLED


@pytest.mark.parametrize("mode", ["live", "real", "", "PAPER", "production"])
def test_every_mode_outside_the_simulated_pair_is_refused(session, mode):
    """An allowlist, not a denylist: an unknown mode must never fall through.

    The vault is deliberately not persisted -- ``ck_vault_mode`` would reject
    most of these -- because the point is that the registry refuses them on its
    own rather than relying on the database having already done so.
    """
    with pytest.raises(V1Error) as raised:
        adapter_for(session, Vault(agent_id=99, name="unpersisted", mode=mode))
    assert raised.value.code == ErrorCode.EXECUTION_DISABLED


@pytest.mark.parametrize("mode", ["paper", "shadow"])
def test_both_adapters_satisfy_the_declared_interface(session, mode):
    assert isinstance(adapter_for(session, vault(session, mode=mode)), ExecutionAdapter)


# Every method the orchestration layer is allowed to call. Spelled out here so
# that adding one to the Protocol without implementing it is a failure rather
# than a gap.
PROTOCOL_METHODS = (
    "get_balance", "get_positions", "submit_order", "cancel_order", "get_order",
    "get_fills", "close_position",
)


def test_the_declared_interface_is_exactly_these_methods():
    declared = {
        name for name, member in vars(ExecutionAdapter).items()
        if callable(member) and not name.startswith("_")
    }
    assert declared == set(PROTOCOL_METHODS)


@pytest.mark.parametrize("mode", ["paper", "shadow"])
@pytest.mark.parametrize("name", PROTOCOL_METHODS)
def test_each_adapter_implements_the_signature_the_interface_declares(session, mode, name):
    """``isinstance`` against a ``runtime_checkable`` Protocol ignores signatures.

    A stub whose methods take no arguments at all satisfies the check above, so
    that check is evidence the *names* exist and nothing more. That is how the
    Protocol came to declare ``close_position(vault_id, market)`` -- a call
    which every adapter refused, for every input, with a 409 that read as
    though the caller's request had been malformed.
    """
    adapter = adapter_for(session, vault(session, mode=mode))
    assert inspect.signature(getattr(type(adapter), name)) == inspect.signature(
        getattr(ExecutionAdapter, name)
    )


# --- direction ------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "side", "expected"),
    [
        ("open", "long", "long"),
        ("increase", "long", "long"),
        ("reduce", "long", "short"),
        ("close", "long", "short"),
        ("open", "short", "short"),
        ("increase", "short", "short"),
        ("reduce", "short", "long"),
        ("close", "short", "long"),
    ],
)
def test_action_and_side_map_to_one_fill_direction(action, side, expected):
    """The mapping Phase 2's ``buy``/``sell`` could not express."""
    assert fill_direction(action, side) == expected


@pytest.mark.parametrize("side", ["buy", "sell", "", None])
def test_a_phase_two_side_has_no_direction(side):
    with pytest.raises(V1Error):
        fill_direction("open", side)


@pytest.mark.parametrize("action", ["buy", "sell", "flip"])
def test_an_unknown_action_has_no_direction(action):
    with pytest.raises(V1Error):
        fill_direction(action, "long")


# --- the paper round trip -------------------------------------------------


def test_a_paper_order_round_trips_through_submit_get_order_and_get_fills(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)

    result = adapter.submit_order(request(session, subject))

    assert isinstance(result, OrderResult)
    assert result.order_id is not None
    assert result.vault_id == subject.id
    assert result.execution_mode == "paper"
    assert result.venue == "paper"
    assert result.market == "BTC-PERP"
    assert result.action == "open"
    assert result.side == "long"
    assert result.status == "filled"
    assert result.filled_quantity == q(Decimal("10"))
    assert result.remaining_quantity == q(Decimal("0"))

    assert adapter.get_order(result.order_id) == result

    fills = adapter.get_fills(result.order_id)
    assert [f.venue_fill_id for f in fills] == [f"sim-{result.order_id}-1"]
    assert isinstance(fills[0], FillResult)
    assert fills[0].quantity == q(Decimal("10"))
    assert utc(fills[0].filled_at) == AT
    assert tuple(fills) == result.fills


def test_a_market_buy_is_priced_exactly_as_the_model_prices_it(session):
    """The adapter must not have a pricing opinion of its own."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()

    result = adapter.submit_order(request(session, subject, quote=quote))

    expected = price_market_order(quote, is_buy=True, quantity=q(Decimal("10")))
    fill = result.fills[0]
    assert fill.price == stored(expected.fill_price)
    assert fill.fee == stored(expected.fee)
    assert fill.is_maker is expected.is_maker
    assert result.fees_paid == stored(expected.fee)
    assert result.average_fill_price == stored(expected.fill_price)
    # The model always charges the spread, the impact and a taker fee, so a
    # buy can never land at or below the ask.
    assert fill.price > quote.ask


def test_opening_a_short_is_priced_off_the_bid(session):
    """Direction, not order type, decides which side of the book is crossed."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()

    result = adapter.submit_order(request(session, subject, quote=quote, side="short"))

    expected = price_market_order(quote, is_buy=False, quantity=q(Decimal("10")))
    assert result.fills[0].price == stored(expected.fill_price)
    assert result.fills[0].price < quote.bid


def test_closing_a_long_is_priced_off_the_bid(session):
    """A close of a long sells, so it hits the bid even though ``side`` is long."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()
    adapter.submit_order(request(session, subject, quote=quote))

    result = adapter.submit_order(
        request(session, subject, quote=quote, action="close", side="long")
    )

    expected = price_market_order(quote, is_buy=False, quantity=q(Decimal("10")))
    assert result.fills[0].price == stored(expected.fill_price)


def test_a_limit_order_that_has_not_crossed_does_not_fill(session):
    """The single most common way a paper record becomes fiction."""
    subject = vault(session)
    adapter = adapter_for(session, subject)

    result = adapter.submit_order(
        request(session, subject, order_type="limit", limit_price=q(Decimal("90")))
    )

    assert result.fills == ()
    assert result.filled_quantity == q(Decimal("0"))
    assert result.status == "submitted"
    assert adapter.get_fills(result.order_id) == []


def test_a_limit_order_carrying_no_limit_price_is_refused(session):
    """Nothing here may guess the bound the agent meant to set.

    ``TradeIntent.limit_price`` is optional and ``order_type`` is a separate
    field, so the two can disagree. A limit order whose missing bound was
    treated as absent would be a market order wearing a limit order's name --
    filled at whatever the book said, which is the outcome the limit existed
    to refuse.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.submit_order(request(session, subject, order_type="limit"))
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.message == "a limit order must carry a limit price"


def test_a_crossing_limit_order_fills_exactly_as_the_model_prices_it(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()

    result = adapter.submit_order(
        request(session, subject, quote=quote, order_type="limit",
                limit_price=q(Decimal("200")))
    )

    expected = price_limit_order(
        quote, is_buy=True, quantity=q(Decimal("10")), limit_price=q(Decimal("200"))
    )
    assert result.fills[0].price == stored(expected.fill_price)
    assert result.fills[0].fee == stored(expected.fee)
    assert result.status == "filled"


def test_an_order_type_the_simulator_cannot_price_is_refused(session):
    """A stop filled at market with nothing modelling the trigger is fiction."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.submit_order(request(session, subject, order_type="stop_market"))
    assert raised.value.code == ErrorCode.VALIDATION_ERROR


def test_an_order_carrying_no_book_is_refused(session):
    """The adapter never fetches market data, so a missing book is fatal."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error):
        adapter.submit_order(
            OrderRequest(intent=intent(session, subject), book=None,
                         quantity=q(Decimal("10")))
        )


@pytest.mark.parametrize("mode", ["paper", "shadow"])
@pytest.mark.parametrize(
    ("prices", "side"),
    [
        ({"ask": "0"}, "long"),
        ({"bid": "0"}, "short"),
        ({"mark": "0"}, "long"),
        ({"bid": "-99", "ask": "-98", "mark": "-99"}, "short"),
    ],
)
def test_a_book_whose_prices_are_not_prices_is_refused(session, mode, prices, side):
    """``synthesize_book`` rejects these; a hand-built ``BookQuote`` bypasses it.

    A non-positive reference price reaches the pricing model's window
    arithmetic and raises ``decimal.DivisionByZero`` -- a 500 behind an
    endpoint. A zero *mark* only ever raised by accident, three layers down in
    position accounting, and on a shadow vault, which does not settle, it did
    not raise at all: the fill was recorded against a book quoting nothing.
    The adapter is the boundary that owns this refusal, so the message is
    pinned to it rather than to whatever happens to notice further down.
    """
    subject = vault(session, mode=mode)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.submit_order(request(session, subject, quote=book(**prices), side=side))
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.message == "book prices must be positive"


@pytest.mark.parametrize("mode", ["paper", "shadow"])
def test_a_crossed_book_is_refused_rather_than_filled_at_an_inverted_price(session, mode):
    """``bid > ask`` is not a market, and a fill priced off one is not a price.

    Verified: a buy against ``bid=101, ask=99`` filled at 99.198 -- below the
    bid it could have sold into instead. Nothing downstream inspects both
    sides of the book at once, so the adapter is where this has to be caught.
    """
    subject = vault(session, mode=mode)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.submit_order(request(session, subject, quote=book(bid="101", ask="99")))
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.message == "book bid cannot exceed its ask"


@pytest.mark.parametrize("quantity", ["0", "-5"])
def test_an_order_with_no_size_is_refused(session, quantity):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error):
        adapter.submit_order(request(session, subject, quantity=quantity))


@pytest.mark.parametrize("quantity", [10.0, "ten", None])
def test_a_quantity_money_will_not_accept_can_never_reach_a_fill(session, quantity):
    """``money`` rejects the type; the adapter must not coerce around it.

    It must not let the refusal escape untyped either. ``q`` raises
    ``ValueError`` for a float and ``InvalidOperation`` for a word, and this
    module's own principle is that a caller mistake must not become a 500, so
    the size is refused the way every other malformed field here is.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.submit_order(
            OrderRequest(intent=intent(session, subject), book=book(), quantity=quantity)
        )
    assert raised.value.code == ErrorCode.VALIDATION_ERROR


def test_a_float_close_size_can_never_reach_a_fill(session):
    """``close_position`` sizes an order too, and converts the same way."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(request(session, subject))
    with pytest.raises(V1Error) as raised:
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long"),
            book=book(), quantity=4.0,
        )
    assert raised.value.code == ErrorCode.VALIDATION_ERROR


def test_the_request_names_the_venue_that_priced_the_order(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(request(session, subject, venue="hyperliquid"))
    assert result.venue == "hyperliquid"


# --- a result is a statement about the persisted row ----------------------


# A price that survives this harness's float round trip unchanged, so the
# assertions below are about where the value was read from and nothing else.
REWRITTEN = q(Decimal("77.25"))


def diverge(session: Session, statement: str, row_id: int) -> None:
    """Move a persisted value without telling the ORM, and return.

    Raw SQL on the session's own connection, inside the same transaction: the
    row on the database changes and the object the session is holding does
    not. That is the divergence the adapter's column reads exist to survive,
    made deterministic -- in the wild it arrives through the identity map,
    where a value read back through a strong reference is the one this process
    computed and the same read after a garbage collection is the one the
    database stored, several ulps away.
    """
    session.connection().execute(text(statement), {"id": row_id})


def test_get_fills_reports_the_persisted_fill_not_the_object_in_the_session(session):
    """SQLAlchemy's identity map is *weak*, so an entity read is not a read.

    A strong reference is held throughout, which is exactly the case where an
    entity read is served from memory and never reaches the database. What an
    adapter reports must not depend on whether a garbage collection has run.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(request(session, subject))

    held = session.get(Fill, result.fills[0].fill_id)
    diverge(session, "UPDATE fills SET price = 77.25 WHERE id = :id", held.id)
    assert held.price != REWRITTEN

    assert adapter.get_fills(result.order_id)[0].price == REWRITTEN
    assert adapter.get_order(result.order_id).fills[0].price == REWRITTEN
    # Still held, so the object could not have been collected out from under
    # the assertions above.
    assert held.price != REWRITTEN


def test_get_order_reports_the_persisted_order_not_the_object_in_the_session(session):
    """The same property for the order's own derived totals."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(request(session, subject))

    held = session.get(Order, result.order_id)
    diverge(session, "UPDATE orders SET average_fill_price = 77.25 WHERE id = :id",
            held.id)
    assert held.average_fill_price != REWRITTEN

    assert adapter.get_order(result.order_id).average_fill_price == REWRITTEN
    assert held.average_fill_price != REWRITTEN


# --- paper settlement -----------------------------------------------------


def test_a_paper_fill_opens_the_position_it_bought(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()

    adapter.submit_order(request(session, subject, quote=quote))

    positions = adapter.get_positions(subject.id)
    assert len(positions) == 1
    held = positions[0]
    assert held.market == "BTC-PERP"
    assert held.side == "long"
    assert held.status == "open"
    assert held.quantity == q(Decimal("10"))
    assert held.entry_price == stored(
        price_market_order(quote, is_buy=True, quantity=q(Decimal("10"))).fill_price
    )
    assert held.notional == q(mul(Decimal("10"), quote.mark))


def test_a_paper_fill_charges_its_fee_to_the_vault_cash(session):
    """Opening costs the fee and nothing else: collateral backs a perp, it is
    not spent on it."""
    subject = vault(session, cash="100000")
    adapter = adapter_for(session, subject)
    quote = book()

    adapter.submit_order(request(session, subject, quote=quote))

    expected = price_market_order(quote, is_buy=True, quantity=q(Decimal("10")))
    assert adapter.get_balance(subject.id).cash == q(sub(Decimal("100000"), expected.fee))


def test_get_balance_reports_the_simulated_collateral(session):
    subject = vault(session, cash="12345.5")
    adapter = adapter_for(session, subject)
    balance = adapter.get_balance(subject.id)
    assert isinstance(balance, Balance)
    assert balance.vault_id == subject.id
    assert balance.asset == subject.base_asset
    assert balance.cash == q(Decimal("12345.5"))


def test_increasing_a_position_reuses_the_row_and_averages_the_entry(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()

    adapter.submit_order(request(session, subject, quote=quote, quantity="10"))
    first_entry = adapter.get_positions(subject.id)[0].entry_price
    adapter.submit_order(
        request(session, subject, quote=quote, quantity="30", action="increase")
    )

    positions = adapter.get_positions(subject.id)
    assert len(positions) == 1
    held = positions[0]
    assert held.quantity == q(Decimal("40"))
    # A larger clip pays more impact, so the average entry has to sit above the
    # first fill rather than merely near it.
    assert held.entry_price > first_entry


def test_closing_a_position_moves_cash_by_exactly_the_realized_pnl(session):
    """The identity that makes a paper track record add up.

    Cash is credited the fill's realized PnL and the position accumulates the
    same number, so the two must move together to the last quantum. Both sides
    are read from the live rows this test holds open, which is what keeps the
    comparison exact on a SQLite harness whose ``Numeric`` columns round-trip
    through a float.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()

    adapter.submit_order(request(session, subject, quote=quote))
    held = adapter.get_positions(subject.id)[0]
    cash_before = adapter.get_balance(subject.id).cash
    realized_before = held.realized_pnl

    adapter.submit_order(
        request(session, subject, quote=quote, action="close", side="long")
    )

    assert held.status == "closed"
    assert held.quantity == q(Decimal("0"))
    assert adapter.get_positions(subject.id) == []
    moved = q(sub(held.realized_pnl, realized_before))
    assert adapter.get_balance(subject.id).cash == q(add(cash_before, moved))
    # Crossing the spread twice and paying two taker fees cannot be profitable
    # against an unchanged book.
    assert moved < q(Decimal("0"))


def test_an_oversized_close_is_refused_rather_than_silently_reversing(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()
    adapter.submit_order(request(session, subject, quote=quote, quantity="10"))

    with pytest.raises(V1Error):
        adapter.submit_order(
            request(session, subject, quote=quote, quantity="25",
                    action="close", side="long")
        )


# --- vault ownership ------------------------------------------------------


def test_an_adapter_never_answers_for_another_vault(session):
    subject = vault(session, agent_id=1)
    other = vault(session, agent_id=2)
    adapter = adapter_for(session, subject)

    with pytest.raises(V1Error):
        adapter.get_balance(other.id)
    with pytest.raises(V1Error):
        adapter.get_positions(other.id)


def test_an_intent_belonging_to_another_vault_is_refused(session):
    subject = vault(session, agent_id=1)
    other = vault(session, agent_id=2)
    adapter = adapter_for(session, subject)

    with pytest.raises(V1Error):
        adapter.submit_order(request(session, other))


def test_an_order_belonging_to_another_vault_is_not_readable(session):
    subject = vault(session, agent_id=1)
    other = vault(session, agent_id=2)
    result = adapter_for(session, other).submit_order(request(session, other))
    adapter = adapter_for(session, subject)

    with pytest.raises(V1Error):
        adapter.get_order(result.order_id)
    with pytest.raises(V1Error):
        adapter.get_fills(result.order_id)
    with pytest.raises(V1Error):
        adapter.cancel_order(result.order_id)


# --- shadow ---------------------------------------------------------------


def test_shadow_prices_a_fill_exactly_as_paper_does(session):
    """A shadow record priced more kindly than paper is evidence of nothing."""
    paper_vault = vault(session, agent_id=1, mode="paper")
    shadow_vault = vault(session, agent_id=2, mode="shadow")
    quote = book()

    on_paper = adapter_for(session, paper_vault).submit_order(
        request(session, paper_vault, quote=quote)
    )
    on_shadow = adapter_for(session, shadow_vault).submit_order(
        request(session, shadow_vault, quote=quote)
    )

    assert on_shadow.fills[0].price == on_paper.fills[0].price
    assert on_shadow.fills[0].fee == on_paper.fills[0].fee
    assert on_shadow.fills[0].quantity == on_paper.fills[0].quantity
    assert on_shadow.status == on_paper.status == "filled"


def test_a_shadow_order_records_its_mode_and_the_venue_it_shadows(session):
    subject = vault(session, mode="shadow")
    result = adapter_for(session, subject).submit_order(request(session, subject))
    assert result.execution_mode == "shadow"
    assert result.venue == "shadow"


@pytest.mark.parametrize(
    ("adapter_class", "mode"),
    [(PaperExecutionAdapter, "paper"), (ShadowExecutionAdapter, "shadow")],
)
def test_an_adapter_refuses_a_vault_that_was_never_persisted(session, adapter_class, mode):
    """``vault.id`` keys every row the adapter goes on to write.

    A ``None`` there does not stay ``None``: ``_own`` would compare every
    caller's vault id against it and refuse, so the adapter would answer for
    no vault at all while looking perfectly constructed.
    """
    with pytest.raises(V1Error) as raised:
        adapter_class(session, Vault(agent_id=1, name="unpersisted", mode=mode))
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.message == "vault must be persisted before it can execute"


def test_a_shadow_adapter_must_name_the_venue_it_shadows(session):
    """``ck_order_shadow_names_its_venue`` makes an unnamed shadow untraceable."""
    with pytest.raises(V1Error):
        ShadowExecutionAdapter(session, vault(session, mode="shadow"), venue="")


def test_shadow_moves_neither_vault_cash_nor_any_position_row(session):
    """The safety property this adapter exists for.

    A shadow fill is priced and recorded, then dropped on the floor as far as
    money is concerned. Both tables are compared column-for-column, including
    the neighbouring paper vault's, so any write at all shows up.
    """
    paper_vault = vault(session, agent_id=1, mode="paper")
    shadow_vault = vault(session, agent_id=2, mode="shadow")
    quote = book()
    # A live paper position on one side, and a position row on the shadow
    # vault's own market so that "untouched" is a real claim.
    adapter_for(session, paper_vault).submit_order(request(session, paper_vault, quote=quote))
    seed_position(session, shadow_vault)

    positions_before = snapshot(session, Position)
    vaults_before = snapshot(session, Vault)
    assert len(positions_before) == 2

    result = adapter_for(session, shadow_vault).submit_order(
        request(session, shadow_vault, quote=quote)
    )

    # The order really did fill; nothing below passes because nothing happened.
    assert result.status == "filled"
    assert result.filled_quantity == q(Decimal("10"))
    assert len(result.fills) == 1

    assert snapshot(session, Position) == positions_before
    assert snapshot(session, Vault) == vaults_before


def test_shadow_records_the_order_and_the_fill_it_priced(session):
    """It writes to exactly two tables, and it does write to them."""
    subject = vault(session, mode="shadow")
    adapter = adapter_for(session, subject)

    result = adapter.submit_order(request(session, subject))

    assert adapter.get_order(result.order_id).status == "filled"
    fills = adapter.get_fills(result.order_id)
    assert len(fills) == 1
    assert fills[0].venue_fill_id == f"sim-{result.order_id}-1"


# --- time in force --------------------------------------------------------


# One fill window here absorbs 0.0005 * 200000 = 100 of notional, so a request
# for 10 units at ~101 is clamped to well under one unit.
THIN = Decimal("200000")


def test_a_thin_book_fills_only_what_one_window_absorbs(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)

    result = adapter.submit_order(request(session, subject, quote=book(volume=THIN)))

    assert q(Decimal("0")) < result.filled_quantity < q(Decimal("10"))
    assert result.status == "partially_filled"
    assert result.remaining_quantity > q(Decimal("0"))


def test_fill_or_kill_fills_nothing_when_it_cannot_fill_everything(session):
    """A partial fill is not a smaller version of a fill-or-kill order."""
    subject = vault(session)
    adapter = adapter_for(session, subject)

    result = adapter.submit_order(
        request(session, subject, quote=book(volume=THIN), time_in_force="fok")
    )

    assert result.fills == ()
    assert result.filled_quantity == q(Decimal("0"))
    assert result.status == "cancelled"
    assert adapter.get_positions(subject.id) == []


def test_immediate_or_cancel_keeps_the_partial_fill_and_kills_the_rest(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)

    result = adapter.submit_order(
        request(session, subject, quote=book(volume=THIN), time_in_force="ioc")
    )

    assert result.filled_quantity > q(Decimal("0"))
    assert result.remaining_quantity > q(Decimal("0"))
    assert result.status == "cancelled"
    assert len(result.fills) == 1


def test_an_immediate_or_cancel_order_that_fills_completely_stays_filled(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(request(session, subject, time_in_force="ioc"))
    assert result.status == "filled"


@pytest.mark.parametrize("time_in_force", ["ioc", "fok"])
def test_a_single_window_order_that_never_crosses_is_cancelled(session, time_in_force):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(
        request(session, subject, order_type="limit", limit_price=q(Decimal("90")),
                time_in_force=time_in_force)
    )
    assert result.status == "cancelled"
    assert result.fills == ()


def test_a_resting_order_that_never_crosses_stays_open(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    result = adapter.submit_order(
        request(session, subject, order_type="limit", limit_price=q(Decimal("90")),
                time_in_force="gtc")
    )
    assert result.status == "submitted"


# --- cancel ---------------------------------------------------------------


def test_cancelling_a_resting_order_cancels_it(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    resting = adapter.submit_order(
        request(session, subject, order_type="limit", limit_price=q(Decimal("90")))
    )

    cancelled = adapter.cancel_order(resting.order_id)

    assert cancelled.status == "cancelled"
    assert adapter.get_order(resting.order_id).status == "cancelled"


def test_cancelling_twice_is_not_an_error(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    resting = adapter.submit_order(
        request(session, subject, order_type="limit", limit_price=q(Decimal("90")))
    )
    adapter.cancel_order(resting.order_id)
    assert adapter.cancel_order(resting.order_id).status == "cancelled"


def test_cancelling_a_filled_order_reports_the_fill_rather_than_raising(session):
    """The ordinary cancel-versus-fill race: the caller reads the outcome."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    done = adapter.submit_order(request(session, subject))

    assert adapter.cancel_order(done.order_id).status == "filled"


# --- close_position -------------------------------------------------------


def test_close_position_flattens_what_the_vault_holds(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()
    adapter.submit_order(request(session, subject, quote=quote))

    result = adapter.close_position(
        subject.id, "BTC-PERP",
        intent=intent(session, subject, action="close", side="long"),
        book=quote,
    )

    assert result.action == "close"
    assert result.filled_quantity == q(Decimal("10"))
    assert adapter.get_positions(subject.id) == []


@pytest.mark.parametrize("omitted", [("intent",), ("book",), ("intent", "book")])
def test_close_position_will_not_invent_market_data_or_an_intent(session, omitted):
    """Neither can be conjured inside the adapter; see the docstring there.

    Both are *required* keyword arguments rather than defaulted ones, so each
    of the three ways of omitting them fails at the caller's own call site.
    Defaulting them to ``None`` type-checks clean at two arguments and turns a
    coding error into a 409 the user reads as "your request was malformed".
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(request(session, subject))
    supplied = {
        "intent": intent(session, subject, action="close", side="long"),
        "book": book(),
    }
    for name in omitted:
        supplied.pop(name)

    with pytest.raises(TypeError):
        adapter.close_position(subject.id, "BTC-PERP", **supplied)


def test_a_close_with_the_wrong_intent_side_cannot_increase_exposure(session):
    """A close is sized *and* aimed by the position row it flattens.

    ``side`` names the traded direction in ``fill_direction`` and the held
    direction here, so a caller supplying the opposite one is an easy mistake.
    Taking the size from the position and the direction from the intent let
    that mistake double the exposure of the position it claimed to flatten,
    with an order row reading ``action='close'`` and nothing raising.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()
    adapter.submit_order(request(session, subject, quote=quote))
    held = adapter.get_positions(subject.id)[0]
    assert (held.side, held.quantity) == ("long", q(Decimal("10")))

    result = adapter.close_position(
        subject.id, "BTC-PERP",
        intent=intent(session, subject, action="close", side="short"),
        book=quote,
    )

    # The order records the leg it flattened, not the one the intent named.
    assert result.side == "long"
    assert result.action == "close"
    assert result.filled_quantity == q(Decimal("10"))
    assert adapter.get_positions(subject.id) == []


def test_close_position_refuses_when_nothing_is_open(session):
    """Pinned to the message, because a bare ``V1Error`` is not evidence.

    With the ``size <= 0`` guard deleted the call still raises -- a zero size
    reaches ``submit_order``, which refuses it as "order quantity must be
    positive". That refusal happens to be safe, but it tells the caller their
    order was malformed rather than that the vault holds nothing to close.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long"), book=book(),
        )
    assert raised.value.code == ErrorCode.VALIDATION_ERROR
    assert raised.value.message == "no open position to close"
    assert raised.value.details == {"market": "BTC-PERP"}


def test_close_position_cannot_open_a_reversed_leg_via_an_explicit_quantity(session):
    """The exposure-increasing path that survived the first fix.

    The ``size <= 0`` guard only covered the default sizing path. With an
    explicit ``quantity`` and nothing open, ``_open_position`` returned ``None``,
    the guard passed, and the direction fell back to ``intent.side`` -- opening a
    fresh reversed leg under an order row that said ``action='close'``.
    """
    subject = vault(session)
    adapter = adapter_for(session, subject)
    with pytest.raises(V1Error) as raised:
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long"),
            book=book(), quantity=Decimal("7"),
        )
    assert raised.value.message == "no open position to close"
    assert session.exec(select(Position)).all() == []
    assert session.exec(select(Order)).all() == []


def test_close_position_refuses_to_close_more_than_is_open(session):
    """Closing past flat is a reversal, which has its own explicit path."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(OrderRequest(
        intent=intent(session, subject, action="open", side="long"),
        book=book(), quantity=Decimal("10"), venue="paper", client_order_id="",
    ))
    with pytest.raises(V1Error) as raised:
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long",
                          client_intent_id="close-too-big"),
            book=book(), quantity=Decimal("25"),
        )
    assert raised.value.message == "a close cannot exceed the open position"
    assert raised.value.details["open_quantity"].startswith("10")
    open_rows = session.exec(select(Position).where(Position.status == "open")).all()
    assert [(row.side, q(row.quantity)) for row in open_rows] == [("long", q(Decimal("10")))]


def test_close_position_names_a_bad_size_rather_than_an_empty_vault(session):
    """A held position with a bad size must not report "nothing to close"."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(OrderRequest(
        intent=intent(session, subject, action="open", side="long"),
        book=book(), quantity=Decimal("10"), venue="paper", client_order_id="",
    ))
    with pytest.raises(V1Error) as raised:
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long",
                          client_intent_id="close-zero"),
            book=book(), quantity=Decimal("0"),
        )
    assert raised.value.message == "a close size must be positive"


def test_close_position_refuses_when_the_position_is_already_flat(session):
    """A closed row is not a position; the unique index keeps it around."""
    subject = vault(session)
    adapter = adapter_for(session, subject)
    quote = book()
    adapter.submit_order(request(session, subject, quote=quote))
    adapter.close_position(
        subject.id, "BTC-PERP",
        intent=intent(session, subject, action="close", side="long"), book=quote,
    )

    with pytest.raises(V1Error) as raised:
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long"), book=quote,
        )
    assert raised.value.message == "no open position to close"


def test_close_position_refuses_an_intent_that_is_not_a_close(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(request(session, subject))
    with pytest.raises(V1Error):
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="reduce", side="long"), book=book(),
        )


def test_close_position_refuses_an_intent_for_another_market(session):
    subject = vault(session)
    adapter = adapter_for(session, subject)
    adapter.submit_order(request(session, subject))
    with pytest.raises(V1Error):
        adapter.close_position(
            subject.id, "BTC-PERP",
            intent=intent(session, subject, action="close", side="long",
                          market="ETH-PERP"),
            book=book(),
        )


def test_a_shadow_close_is_sized_by_its_caller(session):
    """Shadow keeps no simulated position, so it cannot size a close itself."""
    subject = vault(session, mode="shadow")
    adapter = adapter_for(session, subject)
    quote = book()

    result = adapter.close_position(
        subject.id, "BTC-PERP",
        intent=intent(session, subject, action="close", side="long"),
        book=quote, quantity=q(Decimal("4")),
    )

    assert result.execution_mode == "shadow"
    assert result.filled_quantity == q(Decimal("4"))


# --- release gate ---------------------------------------------------------


# Deliberately spelled as a pattern rather than a name: the gate has to catch
# ``LiveExecutionAdapter``, ``real_execution_adapter`` and every other spelling
# somebody reaches for at 2am, not just the one that exists today.
LIVE_ADAPTER = re.compile(r"(?i)(real|live)_?execution_?adapter")


def execution_modules() -> list[ModuleType]:
    """Every module in the package, however deeply nested.

    ``iter_modules`` does not recurse, so a scan built on it reports clean for
    a package it never opened: ``execution/venues/live.py`` defining
    ``LiveExecutionAdapter`` passed the gate below. ``walk_packages`` descends,
    and it needs the prefix because it imports each package it finds.
    """
    package = importlib.import_module("app.v1.execution")
    modules = [package]
    for found in pkgutil.walk_packages(package.__path__, prefix=f"{package.__name__}."):
        modules.append(importlib.import_module(found.name))
    return modules


def test_the_gate_below_actually_scans_the_seam():
    """A scan that imported nothing would pass for the wrong reason forever."""
    scanned = {module.__name__.rsplit(".", 1)[-1] for module in execution_modules()}
    assert {"interface", "model", "paper", "shadow"} <= scanned


def live_adapter_offenders() -> list[str]:
    offenders: list[str] = []
    for module in execution_modules():
        for name in dir(module):
            if LIVE_ADAPTER.search(name):
                offenders.append(f"{module.__name__}.{name}")
            member = getattr(module, name, None)
            if isinstance(member, type):
                offenders.extend(
                    f"{module.__name__}.{name}.{attribute}"
                    for attribute in dir(member)
                    if LIVE_ADAPTER.search(attribute)
                )
    return offenders


def test_no_execution_module_exposes_a_live_or_real_adapter():
    """The guarantee, stated as a property of the namespace rather than a habit."""
    assert live_adapter_offenders() == []


def test_the_gate_catches_a_live_adapter_hidden_in_a_sub_package(tmp_path, monkeypatch):
    """A gate that only reads the top directory is a gate with a door beside it.

    Verified against the previous non-recursive scan: an
    ``execution/venues/live.py`` defining ``LiveExecutionAdapter``, with an
    ``__init__`` that re-exported nothing, passed cleanly. The plant is grafted
    onto the package's ``__path__`` rather than written into the source tree so
    that a failure here can never leave a live-adapter file behind.
    """
    package = importlib.import_module("app.v1.execution")
    planted = tmp_path / "venues"
    planted.mkdir()
    (planted / "__init__.py").write_text("", encoding="utf-8")
    (planted / "live.py").write_text(
        "class LiveExecutionAdapter:\n    pass\n", encoding="utf-8"
    )
    monkeypatch.setattr(package, "__path__", [*package.__path__, str(tmp_path)])

    try:
        offenders = live_adapter_offenders()
    finally:
        for name in [n for n in sys.modules if n.startswith(f"{package.__name__}.venues")]:
            del sys.modules[name]
        if hasattr(package, "venues"):
            delattr(package, "venues")

    assert "app.v1.execution.venues.live.LiveExecutionAdapter" in offenders


def test_no_module_in_the_package_is_named_for_a_live_venue():
    package = importlib.import_module("app.v1.execution")
    names = [found.name for found in pkgutil.iter_modules(package.__path__)]
    assert [name for name in names if LIVE_ADAPTER.search(name)] == []
    assert {"live", "real", "venue"}.isdisjoint(names)


def test_the_registry_serves_exactly_the_two_simulated_modes():
    assert SIMULATED_MODES == frozenset({"paper", "shadow"})


def test_every_adapter_declares_a_mode_the_orders_table_will_accept(session):
    """``ck_order_execution_mode_simulated`` is the last line; agree with it."""
    for mode in sorted(SIMULATED_MODES):
        assert adapter_for(session, Vault(agent_id=1, name="v", mode=mode,
                                          id=1)).execution_mode in EXECUTION_MODES
