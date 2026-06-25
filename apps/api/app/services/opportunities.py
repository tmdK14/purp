"""Homepage intelligence layer: turn scored market rows into ranked, explained
"opportunities" for the Hot-Right-Now feed.

This is market intelligence, NOT trade advice - language stays descriptive
(hot / clean / crowded / expanding), never buy/sell/long/short-now.
"""
from __future__ import annotations

from typing import Optional

from ..config import settings


def window_label(seconds: int) -> str:
    """Human label for the change-signal horizon, e.g. 3600 -> '1h'."""
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


# --- formatting helpers -----------------------------------------------------
def _human_usd(value: Optional[float]) -> str:
    if value is None:
        return "-"
    a = abs(value)
    if a >= 1e9:
        return f"${value / 1e9:.2f}B"
    if a >= 1e6:
        return f"${value / 1e6:.1f}M"
    if a >= 1e3:
        return f"${value / 1e3:.1f}K"
    return f"${value:.0f}"


def _pct(value: Optional[float], decimals: int = 1, signed: bool = True) -> str:
    if value is None:
        return "-"
    sign = "+" if signed and value >= 0 else ""
    return f"{sign}{value:.{decimals}f}%"


def risk_level(risk_score: Optional[float]) -> str:
    """Our risk_score is a cleanliness score (high = calm/safe)."""
    if risk_score is None:
        return "Unknown"
    if risk_score >= 70:
        return "Low"
    if risk_score >= 45:
        return "Medium"
    return "High"


def data_reliability(row: dict) -> float:
    """0-100, fraction of the core tradeable fields that are present."""
    core = ["price", "volume_24h", "funding_rate", "spread_bps", "open_interest_usd"]
    present = sum(1 for k in core if row.get(k) is not None)
    return present / len(core) * 100


# --- metric pills -----------------------------------------------------------
def metric_pills(row: dict) -> list[dict]:
    pills: list[dict] = []
    win = window_label(settings.change_window_seconds)
    pm = row.get("price_change_window")
    if pm is not None:
        # Short-horizon price move: the headline Movers signal.
        pills.append({"label": f"Px {win}", "value": _pct(pm)})
    oi_chg = row.get("oi_change_pct")
    if oi_chg is not None:
        # Label the horizon so a windowed change isn't misread as a 24h move.
        pills.append({"label": f"OI {win}", "value": _pct(oi_chg)})
    elif row.get("open_interest_usd") is not None:
        pills.append({"label": "OI", "value": _human_usd(row["open_interest_usd"])})
    if row.get("volume_24h") is not None:
        pills.append({"label": "Volume", "value": _human_usd(row["volume_24h"])})
    # Annualized funding so rates are comparable across venues with different
    # funding intervals (1h on Hyperliquid/dYdX vs 8h on CEXes).
    afr = row.get("annualized_funding")
    if afr is not None:
        pills.append({"label": "Funding", "value": f"{afr * 100:+.1f}% APR"})
    sp = row.get("spread_bps")
    if sp is not None:
        pills.append({"label": "Spread", "value": f"{sp:.1f} bps"})
    return pills[:4]


# --- generated copy ---------------------------------------------------------
def hot_reason(row: dict) -> str:
    """Terse, metric-led note. Reads like a desk comment, not prose."""
    tags = row.get("status_tags") or []
    parts: list[str] = []

    pm = row.get("price_change_window")
    if pm is not None and abs(pm) >= 1:
        # Lead with the short-horizon price move so Movers read at a glance.
        parts.append(f"px {window_label(settings.change_window_seconds)} {_pct(pm)}")
    oi_chg = row.get("oi_change_pct")
    if "OI Expansion" in tags or (oi_chg is not None and abs(oi_chg) >= 3):
        win = window_label(settings.change_window_seconds)
        parts.append(f"OI {win} {_pct(oi_chg)}" if oi_chg is not None else "OI expanding")
    if "Strong Flow" in tags:
        parts.append("flow active")
    sp = row.get("spread_bps")
    if "Clean" in tags or (sp is not None and sp <= 5):
        parts.append(f"spread {sp:.1f}bps" if sp is not None else "spread tight")
    fr = row.get("funding_rate")
    if fr and "Crowded Longs" not in tags and "Crowded Shorts" not in tags:
        parts.append(f"funding {fr * 100:+.3f}%")
    if "Crowded Longs" in tags:
        parts.append("longs crowded")
    if "Crowded Shorts" in tags:
        parts.append("shorts crowded")
    if "Basis Divergence" in tags:
        parts.append("basis diverging")
    if "High Volatility" in tags:
        parts.append("vol elevated")

    if not parts:
        return row.get("reason") or "Ranks high on current activity."
    head = parts[0][0].upper() + parts[0][1:]
    return ", ".join([head] + parts[1:4]) + "."


def risk_summary(row: dict) -> str:
    tags = row.get("status_tags") or []
    flags: list[str] = []
    if "Crowded Longs" in tags:
        flags.append("longs crowded")
    if "Crowded Shorts" in tags:
        flags.append("shorts crowded")
    if "Wide Spread" in tags:
        flags.append("wide spread")
    if "Thin Liquidity" in tags:
        flags.append("thin liquidity")
    if "High Volatility" in tags:
        flags.append("elevated vol")
    if "Basis Divergence" in tags:
        flags.append("basis diverging")

    if not flags:
        return "No flags; liquidity and positioning read clean."
    head = flags[0][0].upper() + flags[0][1:]
    return ", ".join([head] + flags[1:]) + "."


# --- ranking ----------------------------------------------------------------
def opportunity_score(row: dict) -> float:
    interest = row.get("interest_score") or 0.0
    quality = row.get("quality_score") or 0.0
    reliability = data_reliability(row)

    base = 0.70 * interest + 0.20 * quality + 0.10 * reliability

    # Penalties.
    if quality < 50:
        base *= 0.5  # heavily penalize low-quality markets
    if "Wide Spread" in (row.get("status_tags") or []) or (
        row.get("spread_bps") is not None and row["spread_bps"] > 25
    ):
        base *= 0.8
    if reliability < 60:
        base *= 0.85
    return base


_BUCKETS = {
    "hot",
    "movers",
    "clean",
    "crowded_long",
    "crowded_short",
    "oi_expansion",
    "high_risk",
}

# Minimum short-horizon price move (over the change window) to count as a Mover.
# Below this is noise, not a move; the bucket then ranks by adjusted score.
MOVER_MIN_MOVE_PCT = 1.0


def _vol_multiplier(vol_pct: Optional[float]) -> float:
    """Volatility-normalization factor from the stored volatility percentile.

    A chronically-choppy market (high percentile) is down-weighted so its
    constant swings don't dominate Movers; a normally-calm market making a move
    is rewarded. It is only down-weighted, never hidden (floor 0.75).
    """
    if vol_pct is None:
        return 1.0
    if vol_pct >= 80:
        return 0.75  # always-volatile chop: slight haircut, still shown
    if vol_pct <= 40:
        return 1.10  # calm market breaking out: reward
    return 1.0


def adjusted_mover_score(row: dict) -> float:
    """Rank Movers by 1h move adjusted for quality, liquidity, freshness,
    volatility, and OI/volume confirmation — all from already-stored fields.

    Score rises with a larger move on a cleaner, liquid, fresh, normally-calm
    book, and when rising OI / active flow back the move.
    """
    pm = row.get("price_change_window")
    if pm is None:
        return 0.0
    tags = row.get("status_tags") or []
    q = min(max(row.get("quality_score") or 0, 0), 100)

    mult = 0.5 + 0.5 * (q / 100)  # quality 0->0.5, 100->1.0
    if "Thin Liquidity" in tags:
        mult *= 0.5
    if row.get("stale"):
        mult *= 0.5  # frozen data isn't "moving now"
    mult *= _vol_multiplier(row.get("volatility_score"))

    oi_chg = row.get("oi_change_pct")
    if oi_chg is not None and oi_chg >= 2:
        mult *= 1.15  # positioning building behind the move
    if "Strong Flow" in tags:
        mult *= 1.10  # volume confirmation

    return abs(pm) * mult


def mover_labels(row: dict) -> list[str]:
    """Plain-English badges describing the move's character (Movers only).

    Note: the stored volatility percentile is realized vol that *includes* the
    current move, so almost every mover reads as high-vol — it can't separate
    "calm book that just broke out" from "always choppy". The clean/chop split
    therefore keys off book quality (liquid, tight, quality = a real, tradeable
    move) rather than vol alone; the vol percentile still tempers the *score*.
    """
    pm = row.get("price_change_window")
    if pm is None or abs(pm) < MOVER_MIN_MOVE_PCT:
        return []
    vp = row.get("volatility_score")
    q = row.get("quality_score") or 0
    tags = row.get("status_tags") or []
    thin = "Thin Liquidity" in tags
    clean_book = q >= 60 and not thin and "Wide Spread" not in tags
    extreme_vol = vp is not None and vp >= 80

    labels: list[str] = []
    if extreme_vol and not clean_book:
        labels.append("High-Vol Chop")        # extreme vol on a junky/wide book
    elif clean_book:
        labels.append("Clean Breakout")        # decisive move on a liquid, tight book
    else:
        labels.append("Volatility-Adjusted Move")

    oi_chg = row.get("oi_change_pct")
    if oi_chg is not None and oi_chg >= 2:
        labels.append("Confirmed by OI")
    if "Strong Flow" in tags:
        labels.append("Confirmed by Volume")
    return labels


def _bucket_keep(row: dict, bucket: str) -> bool:
    tags = row.get("status_tags") or []
    if "Dead Market" in tags:
        return False  # never surface dead markets
    thin = "Thin Liquidity" in tags
    q = row.get("quality_score") or 0

    if bucket == "movers":
        # Real, recent price movement on a tradeable book — not illiquid pumps.
        mv = row.get("price_change_window")
        return mv is not None and abs(mv) >= MOVER_MIN_MOVE_PCT and not thin and q >= 50
    if bucket == "clean":
        return q >= 60 and ("Clean" in tags or q >= 75)
    if bucket == "crowded_long":
        return "Crowded Longs" in tags
    if bucket == "crowded_short":
        return "Crowded Shorts" in tags
    if bucket == "oi_expansion":
        return "OI Expansion" in tags
    if bucket == "high_risk":
        risk = row.get("risk_score")
        risk = risk if risk is not None else 100
        return thin or "High Volatility" in tags or "Wide Spread" in tags or risk < 45
    # default "hot": tradeable + interesting, exclude thin unless high-risk bucket
    return q >= 60 and not thin


def build_opportunities(
    rows: list[dict],
    bucket: str = "hot",
    limit: int = 30,
    asset_class: Optional[str] = None,
) -> list[dict]:
    bucket = bucket if bucket in _BUCKETS else "hot"

    # Asset-class segregation: the default crypto feed never shows pre-IPO names,
    # and the pre-IPO category never shows crypto. Pre-IPO markets are new and thin
    # by nature, so they bypass the crypto cleanliness/liquidity gates (which were
    # tuned for deep CEX books) and rank by raw activity instead.
    special = bool(asset_class) and asset_class != "crypto"
    if asset_class:
        rows = [r for r in rows if r.get("asset_class", "crypto") == asset_class]
    else:
        rows = [r for r in rows if r.get("asset_class", "crypto") == "crypto"]

    scored = [r for r in rows if r.get("interest_score") is not None and r.get("quality_score") is not None]

    if special:
        kept = [r for r in scored if "Dead Market" not in (r.get("status_tags") or [])]
        primary = lambda r: r.get("volume_24h") or 0  # noqa: E731
    else:
        kept = [r for r in scored if _bucket_keep(r, bucket)]
        if bucket == "clean":
            primary = lambda r: r.get("quality_score") or 0  # noqa: E731
        elif bucket == "movers":
            primary = adjusted_mover_score
        else:
            primary = opportunity_score

    # Freshness gate: a stale row is frozen data from a degraded source — it is not
    # "moving now", so it must never out-rank live data in the feed. Sort live-first
    # (deprioritize rather than hide, so a broad outage doesn't blank the feed; the
    # UI still flags each stale row with an amber dot). Higher `primary` wins within
    # each freshness tier.
    kept.sort(key=lambda r: (bool(r.get("stale")), -primary(r)))

    cards: list[dict] = []
    for i, r in enumerate(kept[:limit]):
        risk = r.get("risk_score")
        cards.append(
            {
                "rank": i + 1,
                "market_id": r["market_id"],
                "symbol": r["symbol"],
                "base_asset": r["base_asset"],
                "venue": r["venue"],
                "venue_slug": r["venue_slug"],
                "asset_class": r.get("asset_class", "crypto"),
                "price": r.get("price"),
                "price_change_24h": r.get("price_change_24h"),
                "price_change_window": r.get("price_change_window"),
                "volume_24h": r.get("volume_24h"),
                "open_interest_usd": r.get("open_interest_usd"),
                "oi_change_pct": r.get("oi_change_pct"),
                "funding_rate": r.get("funding_rate"),
                "annualized_funding": r.get("annualized_funding"),
                "spread_bps": r.get("spread_bps"),
                "quality_score": r.get("quality_score"),
                "interest_score": r.get("interest_score"),
                "risk_score": risk,
                "age_seconds": r.get("age_seconds"),
                "stale": r.get("stale", False),
                "risk_level": risk_level(risk),
                "main_reason": hot_reason(r),
                "risk_summary": risk_summary(r),
                "metric_pills": metric_pills(r),
                "mover_labels": mover_labels(r),
                "tags": [t for t in (r.get("status_tags") or []) if t and t != "Neutral"],
            }
        )
    return cards


def build_regime(rows: list[dict]) -> dict:
    scored = [r for r in rows if r.get("interest_score") is not None]

    def count(tag: str) -> int:
        return sum(1 for r in scored if tag in (r.get("status_tags") or []))

    return {
        "markets_scanned": len(scored),
        "hot": count("Hot"),
        "crowded_longs": count("Crowded Longs"),
        "crowded_shorts": count("Crowded Shorts"),
        "thin_liquidity": count("Thin Liquidity"),
        "oi_expansion": count("OI Expansion"),
    }
