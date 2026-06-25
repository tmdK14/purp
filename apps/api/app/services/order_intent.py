"""Pre-trade order-intent preview (V3): the bridge from "where" to "execute".

Still **no custody, no API keys, no live orders**. Given a single execution-scored
market row and a hypothetical order (side, size, leverage, holding period), this
produces an honest pre-trade estimate: margin required, slippage-from-depth,
funding cost over the hold, a rough liquidation distance, and notional vs. the
venue's open interest. The trader then hands off to the venue's own deep link.

Honesty rules, enforced by tests:
  * Every estimate that rests on data we don't have is returned as ``None`` with a
    note saying so — we never fabricate a number to fill a field.
  * Anything past the visible order book (size > depth to 50 bps) is flagged, not
    extrapolated into a clean-looking figure.
  * Language stays descriptive. ``long``/``short`` are neutral side labels, not
    advice; we never say buy/sell/long-now/short-now/guaranteed/profit/signal.

Pure and side-effect free for easy testing.
"""
from __future__ import annotations

from typing import Optional

from . import metrics as M
from .execution_scoring import execution_confidence, score_options
from .opportunities import risk_level
from .trade_links import resolve_trade_link

HOURS_PER_YEAR = 365 * 24

# Order-book depth is published in two bands measured from mid: notional (USD)
# resting within 10 bps and within 50 bps on each side. We interpolate marginal
# price impact across those breakpoints; size beyond the 50 bps band is past the
# visible book, so we flag it rather than guess.
_OUTER_BAND_BPS = 50.0
_INNER_BAND_BPS = 10.0

# A taker's worst fill at this estimated slippage (bps) is loud enough to warn on.
_HIGH_SLIPPAGE_BPS = 50.0
# Notional this large relative to the venue's OI is itself a liquidity warning.
_LARGE_VS_OI_PCT = 1.0


def _depth_breakpoints(row: dict, side: str) -> list[tuple[float, float]]:
    """Cumulative (notional_usd, bps_from_mid) points for the side being taken.

    A long lifts the ask; a short hits the bid. Returns the origin plus whichever
    of the 10/50 bps bands are known, ascending. Empty (beyond the origin) means
    no order-book depth is available for this side.
    """
    if side == "long":
        d_inner = row.get("depth_10bps_ask")
        d_outer = row.get("depth_50bps_ask")
    else:
        d_inner = row.get("depth_10bps_bid")
        d_outer = row.get("depth_50bps_bid")

    points: list[tuple[float, float]] = [(0.0, 0.0)]
    if d_inner is not None and d_inner > 0:
        points.append((float(d_inner), _INNER_BAND_BPS))
    if d_outer is not None and d_outer > 0:
        # Guard against an outer band reported smaller than the inner one.
        if len(points) == 1 or d_outer > points[-1][0]:
            points.append((float(d_outer), _OUTER_BAND_BPS))
    return points


def estimate_slippage(row: dict, side: str, notional_usd: float) -> dict:
    """Estimated taker slippage from mid for `notional_usd` on the given side.

    Returns {slippage_bps, slippage_usd, beyond_book, basis}. ``slippage_bps`` is
    None when the order book is unknown (we fall back to half the spread only as a
    floor, and say so). ``beyond_book`` is True when the size exceeds the visible
    depth to 50 bps — the figure is then a *lower bound*, surfaced honestly.
    """
    points = _depth_breakpoints(row, side)
    spread = row.get("spread_bps")
    half_spread = (spread / 2) if spread is not None else None

    if len(points) < 2:
        # No depth on this side. The best honest floor is half the spread (the
        # cost just to cross to the far touch); true slippage is unknown.
        if half_spread is None:
            return {
                "slippage_bps": None,
                "slippage_usd": None,
                "beyond_book": False,
                "basis": "No book or spread on this venue. Slippage not estimable.",
            }
        usd = round(notional_usd * half_spread / 10000, 2)
        return {
            "slippage_bps": round(half_spread, 2),
            "slippage_usd": usd,
            "beyond_book": True,
            "basis": "Depth unknown. Half-spread floor only; realized slippage runs higher.",
        }

    last_notional, last_bps = points[-1]
    if notional_usd > last_notional:
        # Past the visible book. Report the deepest known level as a lower bound.
        usd = round(notional_usd * last_bps / 10000, 2)
        return {
            "slippage_bps": round(last_bps, 2),
            "slippage_usd": usd,
            "beyond_book": True,
            "basis": f"Clip exceeds visible depth to {int(last_bps)} bps. Figure is a floor; size against the live book.",
        }

    # Interpolate the marginal fill level across the band the order lands in.
    bps = last_bps
    for (n0, b0), (n1, b1) in zip(points, points[1:]):
        if notional_usd <= n1:
            span = n1 - n0
            bps = b1 if span == 0 else b0 + (b1 - b0) * (notional_usd - n0) / span
            break
    usd = round(notional_usd * bps / 10000, 2)
    return {
        "slippage_bps": round(bps, 2),
        "slippage_usd": usd,
        "beyond_book": False,
        "basis": f"From book depth within {int(last_bps)} bps of mid.",
    }


def estimate_funding_cost(row: dict, side: str, notional_usd: float, holding_hours: float) -> dict:
    """Funding paid (or received) over the holding period, signed for the trader.

    ``cost_usd`` > 0 means the position pays funding; < 0 means it receives. Longs
    pay when funding is positive; shorts pay when it's negative. None when the
    venue's annualized funding is unknown.
    """
    afr = row.get("annualized_funding")
    if afr is None:
        return {
            "cost_usd": None,
            "annualized_funding": None,
            "holding_hours": holding_hours,
            "basis": "Funding rate is unknown for this venue.",
        }
    fraction = afr * (holding_hours / HOURS_PER_YEAR)
    signed = fraction if side == "long" else -fraction  # long pays positive funding
    direction = "pays" if signed > 0 else "earns" if signed < 0 else "is flat on"
    return {
        "cost_usd": round(signed * notional_usd, 2),
        "annualized_funding": afr,
        "holding_hours": holding_hours,
        "basis": f"{side.capitalize()} {direction} funding at the current rate over ~{holding_hours:g}h.",
    }


def estimate_liquidation(price: Optional[float], side: str, leverage: float) -> dict:
    """Rough liquidation price/distance, ignoring maintenance margin and fees.

    A simplified isolated-margin estimate: the position is liquidated after an
    adverse move of ~1/leverage. Real venue liquidation triggers slightly earlier
    (maintenance margin) — this is explicitly a conservative-direction estimate,
    not a venue figure. None below 1x (no leverage = no liquidation).
    """
    if not price or leverage <= 1:
        return {
            "liquidation_price": None,
            "distance_pct": None,
            "basis": "No leverage, no liquidation." if leverage <= 1 else "Price unknown, no liquidation estimate.",
        }
    distance = 1.0 / leverage
    liq = price * (1 - distance) if side == "long" else price * (1 + distance)
    return {
        "liquidation_price": round(liq, 6),
        "distance_pct": round(distance * 100, 2),
        "basis": "Excludes maintenance margin and fees; the venue triggers slightly earlier.",
    }


def _oi_context(row: dict, notional_usd: float) -> dict:
    oi = row.get("open_interest_usd")
    if not oi:
        return {"notional_vs_oi_pct": None, "basis": "Open interest is unknown for this venue."}
    pct = notional_usd / oi * 100
    return {
        "notional_vs_oi_pct": round(pct, 4),
        "basis": f"Clip is {pct:.3f}% of venue open interest.",
    }


def _warnings(
    row: dict, side: str, leverage: float, slippage: dict, funding: dict, oi: dict
) -> list[str]:
    out: list[str] = []
    if slippage.get("beyond_book"):
        out.append("Clip exceeds the visible book; slippage likely higher")
    elif (slippage.get("slippage_bps") or 0) >= _HIGH_SLIPPAGE_BPS:
        out.append("Slippage is steep at this size")
    if (oi.get("notional_vs_oi_pct") or 0) >= _LARGE_VS_OI_PCT:
        out.append("Clip is large versus open interest")
    if (funding.get("cost_usd") or 0) > 0:
        out.append("Position pays funding over the hold")
    if leverage >= 10:
        out.append("High leverage; small moves liquidate")
    if row.get("stale"):
        out.append("Data delayed; confirm on venue before sizing")
    return out


def build_order_preview(
    row: dict,
    side: str,
    *,
    size_usd: Optional[float] = None,
    size_base: Optional[float] = None,
    leverage: float = 1.0,
    holding_hours: float = 8.0,
) -> dict:
    """Honest pre-trade estimate for a hypothetical order on one market.

    Exactly one of `size_usd` / `size_base` must be given. `row` is a market row
    (from queries.get_rows); it need not be execution-scored yet. Raises
    ValueError on invalid input so the API can return a 400.
    """
    if side not in ("long", "short"):
        raise ValueError("side must be 'long' or 'short'")
    if (size_usd is None) == (size_base is None):
        raise ValueError("provide exactly one of size_usd or size_base")
    if leverage < 1:
        raise ValueError("leverage must be >= 1")
    if holding_hours <= 0:
        raise ValueError("holding_hours must be > 0")

    price = row.get("price")
    if size_usd is not None:
        if size_usd <= 0:
            raise ValueError("size_usd must be > 0")
        notional_usd = float(size_usd)
        base_size = (notional_usd / price) if price else None
    else:
        if size_base <= 0:
            raise ValueError("size_base must be > 0")
        if not price:
            raise ValueError("price unknown for this market; pass size_usd instead")
        base_size = float(size_base)
        notional_usd = base_size * price

    # Ensure execution score/components/confidence exist even from a bare row.
    if "execution_score" not in row:
        row = score_options([row])[0]

    slippage = estimate_slippage(row, side, notional_usd)
    funding = estimate_funding_cost(row, side, notional_usd, holding_hours)
    liquidation = estimate_liquidation(price, side, leverage)
    oi = _oi_context(row, notional_usd)

    # Estimated entry worse than mid by the slippage, in the direction of the take.
    est_entry = None
    if price and slippage.get("slippage_bps") is not None:
        adj = slippage["slippage_bps"] / 10000
        est_entry = round(price * (1 + adj) if side == "long" else price * (1 - adj), 6)

    margin_required = round(notional_usd / leverage, 2)

    low_conf, conf_note = execution_confidence(row, None)
    extra: list[str] = []
    if slippage.get("beyond_book"):
        extra.append("size beyond visible book")
    if extra:
        low_conf = True
        joined = ", ".join(extra)
        conf_note = (conf_note + " " + joined.capitalize() + ".").strip() if conf_note else \
            "Verify before routing. " + joined + "."

    link = resolve_trade_link(row.get("venue_slug", ""), row.get("symbol", ""), row.get("base_asset"))

    return {
        "market_id": row["market_id"],
        "symbol": row["symbol"],
        "venue": row["venue"],
        "side": side,
        "leverage": leverage,
        "holding_hours": holding_hours,
        "reference_price": price,
        "notional_usd": round(notional_usd, 2),
        "base_size": round(base_size, 8) if base_size is not None else None,
        "margin_required_usd": margin_required,
        "estimated_entry_price": est_entry,
        "slippage": slippage,
        "funding": funding,
        "liquidation": liquidation,
        "open_interest_context": oi,
        "execution_score": row.get("execution_score"),
        "risk_level": risk_level(row.get("risk_score")),
        "stale": row.get("stale", False),
        "low_confidence": low_conf,
        "confidence_note": conf_note,
        "warnings": _warnings(row, side, leverage, slippage, funding, oi),
        "disclaimer": (
            "Model output on the latest cached book. Not an order, not advice. "
            "Confirm size and price on the venue."
        ),
        "trade_url": link["trade_url"],
        "is_deep_link": link["is_deep_link"],
    }
