from datetime import datetime, timedelta, timezone

from app.services.vault_trades import derive_trades

START = datetime(2026, 7, 1, tzinfo=timezone.utc)


def _tick(minutes: int, price: float, allocation: float, *, nav: float = 100.0, cost: float = 0.0):
    return {
        "timestamp": START + timedelta(minutes=minutes),
        "price": price,
        "target_allocation": allocation,
        "nav": nav,
        "execution_cost_usd": cost,
        "effective_voices": 4.0,
        "contributing_wallets": 5,
    }


def test_flat_history_produces_no_trades():
    trades = derive_trades([_tick(0, 100, 0.0), _tick(30, 105, 0.0), _tick(60, 95, 0.0)])
    assert trades == []


def test_holding_a_position_is_not_a_trade():
    """Only allocation *changes* are trades — marking an unchanged book is not."""
    trades = derive_trades([_tick(0, 100, 0.5), _tick(30, 120, 0.5), _tick(60, 90, 0.5)])
    assert [t["action"] for t in trades] == ["open"]


def test_actions_are_classified_by_allocation_move():
    trades = derive_trades([
        _tick(0, 100, 0.0),
        _tick(30, 100, 0.4),    # open
        _tick(60, 110, 0.8),    # add
        _tick(90, 120, 0.3),    # trim
        _tick(120, 130, -0.5),  # flip
        _tick(150, 140, 0.0),   # close
    ])
    # Newest first.
    assert [t["action"] for t in trades] == ["close", "flip", "trim", "add", "open"]
    assert [t["side"] for t in trades] == ["buy", "sell", "sell", "buy", "buy"]


def test_rounding_noise_below_threshold_is_not_a_trade():
    trades = derive_trades([_tick(0, 100, 0.5), _tick(30, 100, 0.50002)])
    assert [t["action"] for t in trades] == ["open"]


def test_average_entry_steps_only_on_added_exposure():
    trades = derive_trades([
        _tick(0, 100, 0.5),    # open at 100
        _tick(30, 200, 1.0),   # add 0.5 at 200 -> avg 150
        _tick(60, 300, 0.4),   # trim: entry must stay at 150
    ])
    by_action = {t["action"]: t for t in trades}
    assert by_action["open"]["entry_price"] == 100
    assert by_action["add"]["entry_price"] == 150
    assert by_action["trim"]["entry_price"] == 150


def test_trim_realizes_only_the_closed_fraction():
    # Long 1.0 of a 100 book entered at 100; trim to 0.4 at 150.
    # Closed 0.6 of the book -> 100 * 0.6 * (150/100 - 1) = +30.
    trades = derive_trades([_tick(0, 100, 1.0), _tick(30, 150, 0.4)])
    trim = trades[0]
    assert trim["action"] == "trim"
    assert trim["realized_pnl_usd"] == 30.0
    # The open leg realizes nothing.
    assert trades[1]["realized_pnl_usd"] == 0.0


def test_short_realizes_positive_when_price_falls():
    # Short 0.5 entered at 100, closed at 80: 100 * 0.5 * -1 * (80/100 - 1) = +10.
    trades = derive_trades([_tick(0, 100, -0.5), _tick(30, 80, 0.0)])
    assert trades[0]["action"] == "close"
    assert trades[0]["realized_pnl_usd"] == 10.0


def test_flip_realizes_the_whole_old_leg_and_resets_entry():
    # Long 0.5 at 100, flip to short 0.5 at 120.
    # Realizes 100 * 0.5 * (120/100 - 1) = +10, new entry is 120.
    trades = derive_trades([_tick(0, 100, 0.5), _tick(30, 120, -0.5)])
    flip = trades[0]
    assert flip["action"] == "flip"
    assert flip["realized_pnl_usd"] == 10.0
    assert flip["entry_price"] == 120


def test_reopening_after_cash_uses_a_fresh_entry():
    trades = derive_trades([
        _tick(0, 100, 0.5),
        _tick(30, 120, 0.0),   # close, entry cleared
        _tick(60, 90, 0.5),    # reopen at 90, not averaged against 100
    ])
    assert trades[0]["action"] == "open"
    assert trades[0]["entry_price"] == 90
    assert trades[0]["realized_pnl_usd"] == 0.0


def test_notional_sizes_against_nav_at_the_tick():
    trades = derive_trades([_tick(0, 100, 0.0), _tick(30, 100, 0.25, nav=200.0)])
    assert trades[0]["notional_usd"] == 50.0
    assert trades[0]["from_allocation"] == 0.0
    assert trades[0]["to_allocation"] == 0.25


def test_execution_cost_carries_from_the_tick():
    trades = derive_trades([_tick(0, 100, 0.5, cost=0.02)])
    assert trades[0]["execution_cost_usd"] == 0.02


def test_first_snapshot_already_positioned_reads_as_an_open():
    trades = derive_trades([_tick(0, 100, -0.6)])
    assert len(trades) == 1
    assert trades[0]["action"] == "open"
    assert trades[0]["side"] == "sell"
    assert trades[0]["from_allocation"] == 0.0


def test_trades_are_newest_first():
    trades = derive_trades([_tick(0, 100, 0.5), _tick(30, 100, 0.0), _tick(60, 100, 0.5)])
    stamps = [t["timestamp"] for t in trades]
    assert stamps == sorted(stamps, reverse=True)
