"""Homepage intelligence layer: turn scored market rows into ranked, explained
"opportunities" for the Hot-Right-Now feed.

This is market intelligence, NOT trade advice - language stays descriptive
(hot / clean / crowded / expanding), never buy/sell/long/short-now.
"""
from __future__ import annotations

from typing import Optional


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
    oi_chg = row.get("oi_change_pct")
    if oi_chg is not None:
        pills.append({"label": "OI", "value": _pct(oi_chg)})
    elif row.get("open_interest_usd") is not None:
        pills.append({"label": "OI", "value": _human_usd(row["open_interest_usd"])})
    if row.get("volume_24h") is not None:
        pills.append({"label": "Volume", "value": _human_usd(row["volume_24h"])})
    fr = row.get("funding_rate")
    if fr is not None:
        pct = fr * 100
        pills.append({"label": "Funding", "value": f"{pct:+.4f}%"})
    sp = row.get("spread_bps")
    if sp is not None:
        pills.append({"label": "Spread", "value": f"{sp:.1f} bps"})
    return pills[:4]


# --- generated copy ---------------------------------------------------------
def hot_reason(row: dict) -> str:
    tags = row.get("status_tags") or []
    clauses: list[str] = []

    oi_chg = row.get("oi_change_pct")
    if "OI Expansion" in tags:
        if oi_chg is not None and oi_chg > 0:
            clauses.append(f"open interest is expanding {_pct(oi_chg)}")
        else:
            clauses.append("open interest is expanding")
    elif oi_chg is not None and abs(oi_chg) >= 3:
        verb = "expanding" if oi_chg > 0 else "contracting"
        clauses.append(f"open interest is {verb} {_pct(oi_chg)}")

    if "Strong Flow" in tags:
        clauses.append("volume and flow are active")

    if "Clean" in tags:
        clauses.append("spread is tight and liquidity is clean")
    elif row.get("spread_bps") is not None and row["spread_bps"] <= 5:
        clauses.append("spread remains tight")

    fr = row.get("funding_rate")
    if "Crowded Longs" not in tags and "Crowded Shorts" not in tags and fr:
        side = "positive" if fr > 0 else "negative"
        clauses.append(f"funding is {side} but not extreme")

    if "Basis Divergence" in tags:
        clauses.append("perp price is diverging from index")
    if "High Volatility" in tags:
        clauses.append("volatility is elevated")

    if not clauses:
        # Fall back to the stored explanation, else a generic line.
        return row.get("reason") or "This market is heating up relative to the rest of the universe."

    head = clauses[0][0].upper() + clauses[0][1:]
    extra = clauses[1:3]
    if not extra:
        return head + "."
    return head + ", " + ", ".join(extra) + "."


def risk_summary(row: dict) -> str:
    tags = row.get("status_tags") or []
    flags: list[str] = []
    if "Crowded Longs" in tags:
        flags.append("longs are becoming crowded")
    if "Crowded Shorts" in tags:
        flags.append("shorts are becoming crowded")
    if "Wide Spread" in tags:
        flags.append("spread is wide")
    if "Thin Liquidity" in tags:
        flags.append("liquidity is thin")
    if "High Volatility" in tags:
        flags.append("volatility is elevated")
    if "Basis Divergence" in tags:
        flags.append("perp/index basis is diverging")

    if not flags:
        return "No major risk flags. Conditions look clean right now."
    head = flags[0][0].upper() + flags[0][1:]
    rest = flags[1:]
    if rest:
        return head + ", and " + ", ".join(rest) + "."
    return head + "."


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
    "clean",
    "crowded_long",
    "crowded_short",
    "oi_expansion",
    "high_risk",
}


def _bucket_keep(row: dict, bucket: str) -> bool:
    tags = row.get("status_tags") or []
    if "Dead Market" in tags:
        return False  # never surface dead markets
    thin = "Thin Liquidity" in tags
    q = row.get("quality_score") or 0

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


def build_opportunities(rows: list[dict], bucket: str = "hot", limit: int = 30) -> list[dict]:
    bucket = bucket if bucket in _BUCKETS else "hot"
    scored = [r for r in rows if r.get("interest_score") is not None and r.get("quality_score") is not None]
    kept = [r for r in scored if _bucket_keep(r, bucket)]

    if bucket == "clean":
        kept.sort(key=lambda r: r.get("quality_score") or 0, reverse=True)
    else:
        kept.sort(key=opportunity_score, reverse=True)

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
                "price": r.get("price"),
                "price_change_24h": r.get("price_change_24h"),
                "volume_24h": r.get("volume_24h"),
                "open_interest_usd": r.get("open_interest_usd"),
                "oi_change_pct": r.get("oi_change_pct"),
                "funding_rate": r.get("funding_rate"),
                "spread_bps": r.get("spread_bps"),
                "quality_score": r.get("quality_score"),
                "interest_score": r.get("interest_score"),
                "risk_score": risk,
                "risk_level": risk_level(risk),
                "main_reason": hot_reason(r),
                "risk_summary": risk_summary(r),
                "metric_pills": metric_pills(r),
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
