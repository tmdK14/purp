import math

from app.services import metrics as M


def test_basis_bps():
    assert M.basis_bps(101, 100) == 100.0  # 1% -> 100 bps
    assert M.basis_bps(None, 100) is None
    assert M.basis_bps(100, 0) is None


def test_spread_and_mid():
    assert M.mid_price(99, 101) == 100
    # spread = (101-99)/100 * 10000 = 200 bps
    assert M.spread_bps(99, 101) == 200.0
    assert M.spread_bps(None, 101) is None


def test_orderbook_imbalance():
    assert M.orderbook_imbalance(60, 40) == 0.6
    assert M.orderbook_imbalance(0, 0) is None
    assert M.orderbook_imbalance(None, 40) is None


def test_annualized_funding():
    # 0.0001 per 8h -> 0.0001 * 3 * 365
    assert math.isclose(M.annualized_funding(0.0001, 8), 0.0001 * 3 * 365)
    assert M.annualized_funding(None, 8) is None
    assert M.annualized_funding(0.0001, 0) is None


def test_annualized_funding_rejects_implausible():
    # A real rate (even high) passes through.
    assert M.annualized_funding(0.0005, 8) is not None  # ~55% APR
    # A double-annualized garbage rate (e.g. Variational's annual value misread as
    # per-8h) blows past the sanity bound and is dropped to None.
    assert M.annualized_funding(-0.4428, 8) is None  # would be ~-485x


def test_pct_change():
    assert M.pct_change(110, 100) == 10.0
    assert M.pct_change(100, 0) is None
    assert M.pct_change(None, 100) is None


def test_realized_vol():
    assert M.realized_volatility([]) is None
    assert M.realized_volatility([100]) is None
    v = M.realized_volatility([100, 101, 100, 102])
    assert v is not None and v > 0


def test_realized_vol_time_normalized():
    """Same % moves sampled faster => higher annualized vol. The untimed path
    would (wrongly) rate them equal — this is what makes the vol percentile
    trustworthy when fast/full passes sample at different cadences."""
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fast = [(base + timedelta(seconds=30 * i), 100 * (1.01 ** i)) for i in range(6)]
    slow = [(base + timedelta(seconds=300 * i), 100 * (1.01 ** i)) for i in range(6)]

    vf = M.realized_volatility(fast)
    vs = M.realized_volatility(slow)
    assert vf is not None and vs is not None
    assert vf > vs  # identical price path, faster cadence -> higher realized vol

    # Flat price -> zero vol; out-of-order/dup timestamps don't crash.
    flat = [(base + timedelta(seconds=30 * i), 100.0) for i in range(4)]
    assert M.realized_volatility(flat) == 0.0
    assert M.realized_volatility([(base, 100.0)]) is None


def test_percentile_helpers():
    pool = [1, 2, 3, 4, 5]
    assert M.percentile_rank(5, pool) > M.percentile_rank(1, pool)
    # inverse: lower value scores higher
    assert M.inverse_percentile_score(1, pool) > M.inverse_percentile_score(5, pool)
    assert M.percentile_rank(None, pool) is None
    assert M.percentile_rank(3, []) is None


def test_clamp_and_zscore():
    assert M.clamp_score(150) == 100
    assert M.clamp_score(-10) == 0
    assert M.z_score(12, 10, 2) == 1.0
    assert M.z_score(12, 10, 0) is None
