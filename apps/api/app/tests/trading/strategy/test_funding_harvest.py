"""Tests for the pure funding-harvest decision engine (offline, deterministic).

Every assertion is on pure data: no I/O, no network. The suite also guards the
'no float ever' invariant — a binary artefact in a price/size/rate must never
survive into a decision.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.trading.strategy.funding_feed import FundingObservation
from app.trading.strategy.funding_harvest import (
    HarvestConfig,
    OpenPosition,
    Opportunity,
    evaluate_position,
    net_carry_bps_per_hour,
    paper_enter,
    paper_exit,
    select_opportunity,
)


def _obs(**overrides) -> FundingObservation:
    """A liquid, tradeable observation; override individual fields per test."""
    base = dict(
        market_id=1,
        symbol="AAA",
        signed_hourly_rate=Decimal("0.0005"),  # 5 bps/hour gross
        samples=3,
        spread_bps=Decimal("4"),
        top_depth_usd=Decimal("4000"),
        daily_volume_usd=Decimal("100000"),
        size_decimals=3,
        price_decimals=2,
        min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("10"),
        best_bid=Decimal("100.00"),
        best_ask=Decimal("100.04"),
        status="active",
    )
    base.update(overrides)
    return FundingObservation(**base)


CONFIG = HarvestConfig()


# --------------------------------------------------------------------------- #
# net-carry / spread amortisation maths
# --------------------------------------------------------------------------- #
def test_net_carry_amortises_spread_over_min_hold():
    # gross = 0.0005 * 10_000 = 5 bps/hr; amortised spread = 12 / 4 = 3.
    net = net_carry_bps_per_hour(Decimal("0.0005"), Decimal("12"), CONFIG)
    assert net == Decimal("2")
    assert isinstance(net, Decimal)


def test_net_carry_uses_absolute_signed_rate():
    pos = net_carry_bps_per_hour(Decimal("0.0005"), Decimal("4"), CONFIG)
    neg = net_carry_bps_per_hour(Decimal("-0.0005"), Decimal("4"), CONFIG)
    assert pos == neg == Decimal("4")


# --------------------------------------------------------------------------- #
# direction -> side mapping, both ways
# --------------------------------------------------------------------------- #
def test_positive_signed_rate_maps_to_sell_short_receives():
    opp = select_opportunity([_obs(signed_hourly_rate=Decimal("0.0005"))], CONFIG)
    assert opp is not None
    assert opp.side == "sell"


def test_negative_signed_rate_maps_to_buy_long_receives():
    opp = select_opportunity([_obs(signed_hourly_rate=Decimal("-0.0005"))], CONFIG)
    assert opp is not None
    assert opp.side == "buy"


# --------------------------------------------------------------------------- #
# filters
# --------------------------------------------------------------------------- #
def test_huge_funding_but_low_volume_is_rejected():
    obs = _obs(signed_hourly_rate=Decimal("0.002"), daily_volume_usd=Decimal("1000"))
    assert select_opportunity([obs], CONFIG) is None


def test_tight_spread_but_negligible_funding_is_rejected():
    # 0.5 bps/hr gross, 2 bps spread -> net = 0.5 - 0.5 = 0 < 2 entry hurdle.
    obs = _obs(signed_hourly_rate=Decimal("0.00005"), spread_bps=Decimal("2"))
    assert select_opportunity([obs], CONFIG) is None


def test_wide_spread_is_rejected():
    obs = _obs(spread_bps=Decimal("20"))
    assert select_opportunity([obs], CONFIG) is None


def test_inactive_market_is_rejected():
    assert select_opportunity([_obs(status="paused")], CONFIG) is None


def test_insufficient_samples_is_rejected():
    assert select_opportunity([_obs(samples=2)], CONFIG) is None


def test_depth_below_required_notional_is_rejected():
    # Notional is ~10 USD; a $5 touch cannot absorb it.
    obs = _obs(top_depth_usd=Decimal("5"))
    assert select_opportunity([obs], CONFIG) is None


# --------------------------------------------------------------------------- #
# sizing: venue floors, decimal quantisation, and the no-float invariant
# --------------------------------------------------------------------------- #
def test_sizing_respects_floors_and_quantisation_no_floats():
    opp = select_opportunity([_obs()], CONFIG)
    assert opp is not None
    # Size quantised to size_decimals (3) and above the base floor.
    assert opp.quantity.as_tuple().exponent == -3
    assert opp.quantity >= Decimal("0.001")
    # Notional meets the venue quote minimum and stays under the cap.
    assert opp.notional >= Decimal("10")
    assert opp.notional <= CONFIG.max_notional_usd
    # Price quantised to price_decimals (2).
    assert opp.limit_price.as_tuple().exponent >= -2
    # Nothing is a float.
    for value in (opp.signed_rate, opp.net_bps_per_hour, opp.limit_price, opp.quantity, opp.notional):
        assert isinstance(value, Decimal)
        assert not isinstance(value, float)


def test_sizing_rejected_when_min_viable_exceeds_notional_cap():
    # A $10 venue quote floor cannot fit under a $5 max-notional cap.
    cfg = HarvestConfig(max_notional_usd=Decimal("5"), min_notional_usd=Decimal("5"))
    obs = _obs(min_quote_amount=Decimal("10"))
    assert select_opportunity([obs], cfg) is None


def test_sell_limit_crosses_below_bid_and_quantises():
    opp = select_opportunity([_obs(signed_hourly_rate=Decimal("0.0005"))], CONFIG)
    assert opp is not None and opp.side == "sell"
    # cross_bps=10 -> 100.00 * (1 - 0.001) = 99.90, at price tick 0.01.
    assert opp.limit_price == Decimal("99.90")


def test_buy_limit_crosses_above_ask_and_quantises():
    opp = select_opportunity([_obs(signed_hourly_rate=Decimal("-0.0005"))], CONFIG)
    assert opp is not None and opp.side == "buy"
    # 100.04 * (1 + 0.001) = 100.14004 -> rounded DOWN to 100.14.
    assert opp.limit_price == Decimal("100.14")


# --------------------------------------------------------------------------- #
# ranking: highest NET carry, not highest raw funding
# --------------------------------------------------------------------------- #
def test_ranking_picks_highest_net_not_highest_raw_funding():
    # A: 10 bps/hr gross but wide spread -> net 10 - 14/4 = 6.5
    high_raw = _obs(
        market_id=1, symbol="AAA",
        signed_hourly_rate=Decimal("0.0010"), spread_bps=Decimal("14"),
    )
    # B: 9 bps/hr gross, tight spread -> net 9 - 2/4 = 8.5 (wins on NET)
    high_net = _obs(
        market_id=2, symbol="BBB",
        signed_hourly_rate=Decimal("0.0009"), spread_bps=Decimal("2"),
    )
    opp = select_opportunity([high_raw, high_net], CONFIG)
    assert opp is not None
    assert opp.symbol == "BBB"
    assert opp.net_bps_per_hour == Decimal("8.5")


def test_empty_and_all_rejected_return_none():
    assert select_opportunity([], CONFIG) is None
    assert select_opportunity([_obs(daily_volume_usd=Decimal("1"))], CONFIG) is None


# --------------------------------------------------------------------------- #
# exit logic
# --------------------------------------------------------------------------- #
def _short() -> OpenPosition:
    return OpenPosition(
        market_id=1, symbol="AAA", side="sell",
        entry_price=Decimal("100"), quantity=Decimal("0.1"),
    )


def test_hold_when_healthy():
    d = evaluate_position(_short(), _obs(best_ask=Decimal("100")), CONFIG)
    assert d.action == "HOLD"
    assert d.should_exit is False


def test_exit_on_funding_sign_flip():
    # Short receives on positive funding; a negative signed rate flips against it.
    obs = _obs(signed_hourly_rate=Decimal("-0.0005"), best_ask=Decimal("100"))
    d = evaluate_position(_short(), obs, CONFIG)
    assert d.action == "EXIT"
    assert d.reason == "funding_flip"


def test_exit_on_carry_decay_below_exit_threshold():
    # net = 0.5 - 0.5 = 0 < exit hurdle (1); still positive so NOT a flip.
    obs = _obs(
        signed_hourly_rate=Decimal("0.00005"),
        spread_bps=Decimal("2"),
        best_ask=Decimal("100"),
    )
    d = evaluate_position(_short(), obs, CONFIG)
    assert d.action == "EXIT"
    assert d.reason == "carry_decay"


def test_exit_on_stop_loss():
    # Short entered at 100; ask now 104 -> 400 bps unrealised loss >= 300.
    obs = _obs(best_ask=Decimal("104"))
    d = evaluate_position(_short(), obs, CONFIG)
    assert d.action == "EXIT"
    assert d.reason == "stop_loss"
    assert d.unrealised_loss_bps == Decimal("400")


def test_exit_on_illiquid_or_inactive():
    d = evaluate_position(_short(), _obs(status="paused", best_ask=Decimal("100")), CONFIG)
    assert d.action == "EXIT"
    assert d.reason == "inactive_or_illiquid"


def test_long_stop_loss_uses_best_bid():
    long = OpenPosition(
        market_id=1, symbol="AAA", side="buy",
        entry_price=Decimal("100"), quantity=Decimal("0.1"),
    )
    obs = _obs(signed_hourly_rate=Decimal("-0.0005"), best_bid=Decimal("96"))
    d = evaluate_position(long, obs, CONFIG)
    assert d.reason == "stop_loss"
    assert d.unrealised_loss_bps == Decimal("400")


# --------------------------------------------------------------------------- #
# hysteresis: no thrash between exit and re-entry
# --------------------------------------------------------------------------- #
def test_hysteresis_holds_between_thresholds_but_does_not_reenter():
    # net = 2 - 0.5 = 1.5: above the exit hurdle (1) but below the entry hurdle (2).
    obs = _obs(
        signed_hourly_rate=Decimal("0.0002"),
        spread_bps=Decimal("2"),
        best_ask=Decimal("100"),
    )
    # A held position stays held...
    held = evaluate_position(_short(), obs, CONFIG)
    assert held.action == "HOLD"
    # ...but a fresh scan will NOT re-enter it -> cannot thrash.
    assert select_opportunity([obs], CONFIG) is None


# --------------------------------------------------------------------------- #
# paper decisions (audit trail)
# --------------------------------------------------------------------------- #
def test_paper_enter_records_intended_order():
    opp = select_opportunity([_obs()], CONFIG)
    assert opp is not None
    ts = datetime(2026, 8, 13, tzinfo=timezone.utc)
    rec = paper_enter(opp, timestamp=ts)
    assert rec.action == "ENTER"
    assert rec.market == "AAA"
    assert rec.side == opp.side
    assert rec.size == opp.quantity
    assert rec.price == opp.limit_price
    assert isinstance(rec.size, Decimal)


def test_paper_exit_flips_side_for_close():
    pos = _short()
    obs = _obs(best_ask=Decimal("104"))
    d = evaluate_position(pos, obs, CONFIG)
    ts = datetime(2026, 8, 13, tzinfo=timezone.utc)
    rec = paper_exit(pos, d, price=Decimal("104"), timestamp=ts)
    assert rec.action == "EXIT"
    assert rec.side == "buy"  # closing a short
    assert rec.rationale == "stop_loss"


# --------------------------------------------------------------------------- #
# config invariants
# --------------------------------------------------------------------------- #
def test_config_defaults():
    c = HarvestConfig()
    assert c.min_daily_volume_usd == Decimal("50000")
    assert c.max_spread_bps == Decimal("15")
    assert c.min_net_carry_bps_per_hour == Decimal("2")
    assert c.min_hold_hours == Decimal("4")
    assert c.exit_carry_bps_per_hour == Decimal("1")
    assert c.stop_loss_bps == Decimal("300")
    assert c.min_notional_usd == Decimal("10")
    assert c.require_samples == 3


def test_config_rejects_non_hysteretic_thresholds():
    with pytest.raises(ValueError):
        HarvestConfig(
            min_net_carry_bps_per_hour=Decimal("1"),
            exit_carry_bps_per_hour=Decimal("1"),
        )


def test_config_rejects_float_threshold():
    with pytest.raises(TypeError):
        HarvestConfig(max_spread_bps=15.0)  # type: ignore[arg-type]
