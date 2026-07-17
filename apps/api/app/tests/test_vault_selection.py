from app.services.vault_selection import (
    execution_cost_bps, potential_score, route_venue,
)


def _row(**overrides):
    row = {
        "base_asset": "BTC", "venue_slug": "hyperliquid", "market_id": "hyperliquid:BTC",
        "price": 100_000.0, "spread_bps": 2.0, "liquidity_score": 80.0,
        "interest_score": 70.0, "stale": False,
    }
    row.update(overrides)
    return row


def test_execution_cost_is_half_spread_plus_impact():
    assert execution_cost_bps(_row(spread_bps=4.0)) == 4.0


def test_execution_cost_is_unknown_without_a_book():
    assert execution_cost_bps(_row(spread_bps=None)) is None


def test_route_picks_the_cheapest_venue_to_cross():
    rows = [
        _row(venue_slug="hyperliquid", spread_bps=6.0),
        _row(venue_slug="lighter", spread_bps=1.0),
    ]
    assert route_venue(rows, "BTC")["venue_slug"] == "lighter"


def test_route_breaks_cost_ties_on_book_depth():
    rows = [
        _row(venue_slug="hyperliquid", spread_bps=2.0, liquidity_score=40.0),
        _row(venue_slug="lighter", spread_bps=2.0, liquidity_score=90.0),
    ]
    assert route_venue(rows, "BTC")["venue_slug"] == "lighter"


def test_route_refuses_stale_or_unpriced_venues():
    # Marking against a stale price would invent a return the vault never earned.
    assert route_venue([_row(stale=True)], "BTC") is None
    assert route_venue([_row(price=None)], "BTC") is None
    assert route_venue([_row(spread_bps=None)], "BTC") is None
    assert route_venue([_row()], "ETH") is None


def test_route_prefers_a_priced_venue_over_a_stale_cheaper_one():
    rows = [
        _row(venue_slug="lighter", spread_bps=0.5, stale=True),
        _row(venue_slug="hyperliquid", spread_bps=8.0),
    ]
    assert route_venue(rows, "BTC")["venue_slug"] == "hyperliquid"


def test_potential_rewards_breadth_and_conviction_over_feed_interest():
    covered = potential_score(
        effective_voices=8, raw_verdict=0.9, interest_score=10, cost_bps=2,
    )
    hyped = potential_score(
        effective_voices=3, raw_verdict=0.15, interest_score=100, cost_bps=2,
    )
    assert covered > hyped


def test_potential_penalizes_expensive_execution():
    cheap = potential_score(effective_voices=5, raw_verdict=0.5, interest_score=50, cost_bps=1)
    dear = potential_score(effective_voices=5, raw_verdict=0.5, interest_score=50, cost_bps=24)
    assert cheap > dear


def test_potential_stays_bounded_and_survives_a_missing_interest_score():
    top = potential_score(effective_voices=99, raw_verdict=5.0, interest_score=100, cost_bps=0)
    assert 0 <= top <= 100
    assert potential_score(
        effective_voices=4, raw_verdict=0.3, interest_score=None, cost_bps=2,
    ) > 0
