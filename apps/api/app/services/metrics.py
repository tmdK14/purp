"""Pure metric math + statistical utility functions.

Everything here is deterministic and side-effect free so it is trivially
testable. Functions tolerate None/missing inputs by returning None.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence, Union

SECONDS_PER_YEAR = 365 * 24 * 3600


# ---------------------------------------------------------------------------
# Derived market metrics
# ---------------------------------------------------------------------------
def basis_bps(mark_price: Optional[float], index_price: Optional[float]) -> Optional[float]:
    if mark_price is None or index_price is None or index_price == 0:
        return None
    return ((mark_price - index_price) / index_price) * 10000


def mid_price(best_bid: Optional[float], best_ask: Optional[float]) -> Optional[float]:
    if best_bid is None or best_ask is None:
        return None
    return (best_bid + best_ask) / 2


def spread_bps(best_bid: Optional[float], best_ask: Optional[float]) -> Optional[float]:
    mid = mid_price(best_bid, best_ask)
    if mid is None or mid == 0 or best_ask is None or best_bid is None:
        return None
    return ((best_ask - best_bid) / mid) * 10000


def orderbook_imbalance(bid_depth: Optional[float], ask_depth: Optional[float]) -> Optional[float]:
    if bid_depth is None or ask_depth is None:
        return None
    total = bid_depth + ask_depth
    if total == 0:
        return None
    return bid_depth / total


# Beyond this annualized funding magnitude (as a fraction; 100 = 10,000% APR) a
# value is far more likely a venue normalization bug (e.g. a rate annualized
# twice) than a real funding rate, so we treat it as missing rather than let it
# top the feed and poison the interest score. Real funding — even in extreme
# squeezes with capped rates — stays well below this.
FUNDING_APR_SANITY_BOUND = 100.0


def annualized_funding(
    funding_rate: Optional[float], funding_interval_hours: Optional[float]
) -> Optional[float]:
    if funding_rate is None or not funding_interval_hours:
        return None
    annual = funding_rate * (24 / funding_interval_hours) * 365
    if abs(annual) > FUNDING_APR_SANITY_BOUND:
        return None  # implausible — drop rather than trust
    return annual


def pct_change(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    if current is None or previous in (None, 0):
        return None
    return ((current - previous) / previous) * 100


def _to_epoch_seconds(ts) -> Optional[float]:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.timestamp()
    if isinstance(ts, (int, float)):
        return float(ts)
    return None


def realized_volatility(
    points: Sequence[Union[float, tuple]],
) -> Optional[float]:
    """Realized volatility as a percentage, comparable across markets.

    Accepts either:
      * a sequence of ``(timestamp, price)`` pairs — the production path. Returns
        an **annualized** vol that is time-normalized: each squared return is
        divided by the actual gap between samples, so a market sampled on a 30s
        fast pass and one sampled on a 5min full pass are directly comparable.
        This is what makes the volatility percentile trustworthy when collection
        cadence is irregular.
      * a plain sequence of prices — legacy/uniform path: per-step return std (not
        annualized). Only meaningful when samples are evenly spaced.

    Returns None with fewer than 2 usable points.
    """
    if not points or len(points) < 2:
        return None

    if isinstance(points[0], (tuple, list)):
        pts: list[tuple[float, float]] = []
        for item in points:
            ts, price = item
            secs = _to_epoch_seconds(ts)
            if secs is not None and price is not None and price > 0:
                pts.append((secs, price))
        pts.sort(key=lambda x: x[0])
        if len(pts) < 2:
            return None
        # Mean of per-second variance contributions (r^2 / dt), assuming ~zero
        # mean drift over short horizons. Annualize to a yearly vol percentage.
        contribs: list[float] = []
        for i in range(1, len(pts)):
            dt = pts[i][0] - pts[i - 1][0]
            if dt <= 0:
                continue  # duplicate/out-of-order timestamp
            r = (pts[i][1] - pts[i - 1][1]) / pts[i - 1][1]
            contribs.append((r * r) / dt)
        if not contribs:
            return None
        per_sec_var = sum(contribs) / len(contribs)
        return ((per_sec_var * SECONDS_PER_YEAR) ** 0.5) * 100

    clean = [p for p in points if p is not None and p > 0]
    if len(clean) < 2:
        return None
    rets = [(clean[i] - clean[i - 1]) / clean[i - 1] for i in range(1, len(clean))]
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return (var ** 0.5) * 100


# ---------------------------------------------------------------------------
# Statistical utilities used by the scoring model
# ---------------------------------------------------------------------------
def clamp_score(value: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, value))


def percentile_rank(value: Optional[float], values: Sequence[float]) -> Optional[float]:
    """Return the percentile (0-100) of `value` within `values`.

    Higher value -> higher percentile. None inputs are ignored.
    """
    if value is None:
        return None
    pool = [v for v in values if v is not None]
    if not pool:
        return None
    below = sum(1 for v in pool if v < value)
    equal = sum(1 for v in pool if v == value)
    return clamp_score(((below + 0.5 * equal) / len(pool)) * 100)


def inverse_percentile_score(value: Optional[float], values: Sequence[float]) -> Optional[float]:
    """Percentile where *lower* raw values score *higher* (e.g. spread)."""
    pr = percentile_rank(value, values)
    if pr is None:
        return None
    return clamp_score(100 - pr)


def z_score(
    value: Optional[float], rolling_mean: Optional[float], rolling_std: Optional[float]
) -> Optional[float]:
    if value is None or rolling_mean is None or not rolling_std:
        return None
    return (value - rolling_mean) / rolling_std
