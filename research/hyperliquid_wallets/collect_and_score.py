"""Reproducible Hyperliquid wallet due-diligence collector.

Sources are timestamped raw public endpoints. Metrics derived from bounded API
history are named as proxies instead of being presented as audited facts.
"""
from __future__ import annotations

import asyncio
import csv
import json
import math
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
AS_OF = datetime.now(timezone.utc)
AS_OF_MS = int(AS_OF.timestamp() * 1000)
INFO = "https://api.hyperliquid.xyz/info"
LEADERBOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
MAX_CANDIDATES = 180
DETAIL_CANDIDATES = 70


def f(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def windows(row):
    return {name: values for name, values in row["windowPerformances"]}


def clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def pct_rank(values: list[float], value: float) -> float:
    if not values:
        return 0.0
    return sum(v <= value for v in values) / len(values)


async def post(client: httpx.AsyncClient, body: dict, attempts=7):
    delay = 1.0
    for attempt in range(attempts):
        try:
            response = await client.post(INFO, json=body)
            if response.status_code == 429:
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)
                continue
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, json.JSONDecodeError):
            if attempt == attempts - 1:
                raise
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)
    raise RuntimeError("request exhausted")


def initial_candidate_score(row):
    w = windows(row)
    pnl = f(w["allTime"]["pnl"])
    month = f(w["month"]["pnl"])
    week = f(w["week"]["pnl"])
    roi = f(w["allTime"]["roi"])
    month_vlm = f(w["month"]["vlm"])
    value = f(row["accountValue"])
    positive_windows = sum(x > 0 for x in (week, month, pnl))
    return (
        math.log10(max(1, pnl)) * 7
        + math.log10(max(1, month_vlm)) * 2
        + math.log10(max(1, value))
        + positive_windows * 8
        + clamp(math.log10(max(1, 1 + max(0, roi))) / 2) * 8
        + clamp(month / max(100_000, value), -1, 1) * 5
    )


def select_candidates(rows):
    eligible = []
    for row in rows:
        w = windows(row)
        if f(w["allTime"]["pnl"]) < 250_000:
            continue
        if f(row["accountValue"]) < 50_000:
            continue
        if f(w["month"]["vlm"]) < 1_000_000:
            continue
        if f(w["month"]["pnl"]) <= 0 and f(w["week"]["pnl"]) <= 0:
            continue
        eligible.append((initial_candidate_score(row), row))
    return [row for _, row in sorted(eligible, key=lambda item: item[0], reverse=True)[:MAX_CANDIDATES]]


async def base_detail(client, semaphore, row):
    address = row["ethAddress"].lower()
    async with semaphore:
        try:
            portfolio, state = await asyncio.gather(
                post(client, {"type": "portfolio", "user": address}),
                post(client, {"type": "clearinghouseState", "user": address}),
            )
            await asyncio.sleep(0.12)
            return address, {"portfolio": portfolio, "state": state, "error": None}
        except Exception as exc:  # noqa: BLE001
            return address, {"portfolio": [], "state": {}, "error": type(exc).__name__}


def series_at(history, cutoff_ms):
    eligible = [(int(ts), f(value)) for ts, value in history if int(ts) <= cutoff_ms]
    return eligible[-1][1] if eligible else (f(history[0][1]) if history else 0.0)


def portfolio_metrics(portfolio):
    sections = dict(portfolio or [])
    data = sections.get("perpAllTime") or sections.get("allTime") or {}
    pnl_hist = [(int(ts), f(v)) for ts, v in data.get("pnlHistory", [])]
    av_hist = [(int(ts), f(v)) for ts, v in data.get("accountValueHistory", [])]
    if len(pnl_hist) < 2:
        return {}
    current_pnl = pnl_hist[-1][1]
    changes = [pnl_hist[i][1] - pnl_hist[i - 1][1] for i in range(1, len(pnl_hist))]
    returns = []
    for i, change in enumerate(changes):
        denom = av_hist[i][1] if i < len(av_hist) else 0
        if denom > 10_000:
            returns.append(change / denom)
    elapsed_days = max(1.0, (pnl_hist[-1][0] - pnl_hist[0][0]) / 86_400_000)
    intervals_per_year = len(changes) / elapsed_days * 365
    sharpe = None
    if len(returns) >= 5 and statistics.pstdev(returns) > 0:
        sharpe = statistics.mean(returns) / statistics.pstdev(returns) * math.sqrt(max(1, intervals_per_year))
    peak = pnl_hist[0][1]
    max_dd = 0.0
    for _, value in pnl_hist:
        peak = max(peak, value)
        max_dd = max(max_dd, peak - value)
    median_equity = statistics.median([v for _, v in av_hist if v > 0]) if any(v > 0 for _, v in av_hist) else 0
    monthly = defaultdict(list)
    for ts, value in pnl_hist:
        key = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m")
        monthly[key].append(value)
    monthly_changes = [values[-1] - values[0] for values in monthly.values() if len(values) > 1]
    positive_month_ratio = sum(v > 0 for v in monthly_changes) / len(monthly_changes) if monthly_changes else None
    return {
        "history_start": datetime.fromtimestamp(pnl_hist[0][0] / 1000, tz=timezone.utc).isoformat(),
        "history_days": elapsed_days,
        "pnl_90d": current_pnl - series_at(pnl_hist, AS_OF_MS - 90 * 86_400_000),
        "pnl_1y": current_pnl - series_at(pnl_hist, AS_OF_MS - 365 * 86_400_000),
        "sharpe_like": sharpe,
        "max_drawdown_usd_proxy": max_dd,
        "max_drawdown_pct_proxy": max_dd / median_equity if median_equity else None,
        "largest_observed_interval_loss": min(changes) if changes else None,
        "positive_month_ratio": positive_month_ratio,
        "observed_months": len(monthly_changes),
        "pnl_history_points": len(pnl_hist),
    }


def current_risk_metrics(state):
    summary = state.get("marginSummary") or {}
    account_value = f(summary.get("accountValue"))
    notional = f(summary.get("totalNtlPos"))
    margin = f(summary.get("totalMarginUsed"))
    positions = []
    for wrapped in state.get("assetPositions") or []:
        p = wrapped.get("position") or {}
        size = f(p.get("szi"))
        if not size:
            continue
        leverage = f((p.get("leverage") or {}).get("value"))
        positions.append({
            "coin": p.get("coin"), "size": size, "notional": abs(f(p.get("positionValue"))),
            "leverage": leverage, "unrealized_pnl": f(p.get("unrealizedPnl")),
            "liquidation_price": f(p.get("liquidationPx"), None),
        })
    weights = sum(p["notional"] for p in positions)
    avg_lev = sum(p["notional"] * p["leverage"] for p in positions) / weights if weights else None
    return {
        "current_account_value": account_value,
        "current_unrealized_pnl": sum(p["unrealized_pnl"] for p in positions),
        "current_notional": notional,
        "current_margin_used": margin,
        "current_margin_usage_pct": margin / account_value if account_value else None,
        "current_effective_leverage": notional / account_value if account_value else None,
        "current_avg_configured_leverage": avg_lev,
        "current_max_configured_leverage": max((p["leverage"] for p in positions), default=None),
        "current_positions": positions,
    }


async def fetch_fills(client, semaphore, address, days=365):
    async with semaphore:
        try:
            # Official endpoint: at most the 2,000 most recent fills. This is a
            # bounded behavioral sample, never described as lifetime history.
            out = await post(client, {
                "type": "userFills", "user": address, "aggregateByTime": True,
            }, attempts=4)
            return out or []
        except Exception:
            return []


def fill_metrics(fills):
    if not fills:
        return {}
    fills = sorted(fills, key=lambda x: int(x.get("time") or 0))
    closing = [x for x in fills if abs(f(x.get("closedPnl"))) > 1e-12]
    winners = [f(x["closedPnl"]) for x in closing if f(x["closedPnl"]) > 0]
    losers = [f(x["closedPnl"]) for x in closing if f(x["closedPnl"]) < 0]
    notionals = Counter()
    long_ntl = short_ntl = 0.0
    cycles = []
    entry_time = {}
    liquidations = 0
    for item in fills:
        coin = str(item.get("coin") or "")
        ntl = abs(f(item.get("px")) * f(item.get("sz")))
        notionals[coin] += ntl
        if item.get("side") == "B": long_ntl += ntl
        else: short_ntl += ntl
        if "liquidat" in str(item.get("dir") or "").lower(): liquidations += 1
        start_pos = f(item.get("startPosition"))
        signed = f(item.get("sz")) * (1 if item.get("side") == "B" else -1)
        end_pos = start_pos + signed
        ts = int(item.get("time") or 0)
        if abs(start_pos) < 1e-12 and abs(end_pos) > 1e-12:
            entry_time[coin] = ts
        elif start_pos * end_pos <= 0 and coin in entry_time:
            cycles.append((ts - entry_time.pop(coin)) / 3_600_000)
            if abs(end_pos) > 1e-12: entry_time[coin] = ts
    span_days = max(1 / 24, (int(fills[-1].get("time") or 0) - int(fills[0].get("time") or 0)) / 86_400_000)
    total_ntl = long_ntl + short_ntl
    gross_profit = sum(winners)
    gross_loss = -sum(losers)
    return {
        "fills_observed": len(fills), "fills_capped": len(fills) >= 2_000,
        "fill_history_start": datetime.fromtimestamp(int(fills[0].get("time") or 0) / 1000, tz=timezone.utc).isoformat(),
        "fills_per_day": len(fills) / span_days,
        "closing_pnl_events": len(closing),
        "realizing_fill_win_rate": len(winners) / len(closing) if closing else None,
        "average_winner_usd": statistics.mean(winners) if winners else None,
        "average_loser_usd": statistics.mean(losers) if losers else None,
        "largest_winning_fill_usd": max(winners) if winners else None,
        "largest_losing_fill_usd": min(losers) if losers else None,
        "profit_factor_fill_proxy": gross_profit / gross_loss if gross_loss else None,
        "top_win_concentration": max(winners) / gross_profit if winners and gross_profit else None,
        "fees_paid_observed": sum(f(x.get("fee")) for x in fills),
        "taker_ratio": sum(bool(x.get("crossed")) for x in fills) / len(fills),
        "long_notional_pct": long_ntl / total_ntl if total_ntl else None,
        "short_notional_pct": short_ntl / total_ntl if total_ntl else None,
        "median_completed_position_hours": statistics.median(cycles) if cycles else None,
        "completed_position_cycles": len(cycles),
        "preferred_markets": [coin for coin, _ in notionals.most_common(5)],
        "market_concentration_pct": notionals.most_common(1)[0][1] / sum(notionals.values()) if notionals else None,
        "liquidation_tagged_fills": liquidations,
    }


def style(metric):
    freq = metric.get("fills_per_day") or 0
    hold = metric.get("median_completed_position_hours")
    long_pct = metric.get("long_notional_pct")
    if freq >= 75 or (hold is not None and hold <= 0.5 and freq >= 25):
        base = "high-frequency/scalping"
    elif hold is not None and hold >= 18:
        base = "swing/position"
    elif hold is not None and hold >= 3:
        base = "intraday/multi-hour"
    else:
        base = "active/undetermined"
    bias = "balanced"
    if long_pct is not None and long_pct >= 0.65: bias = "long-biased"
    elif long_pct is not None and long_pct <= 0.35: bias = "short-biased"
    return f"{base}; {bias}"


def score_wallets(metrics):
    profit_values = [math.log10(max(1, m["all_time_pnl"])) for m in metrics]
    month_values = [m["pnl_30d"] for m in metrics]
    sharpe_values = [m.get("sharpe_like") or -10 for m in metrics]
    for m in metrics:
        profitability = 12 * pct_rank(profit_values, math.log10(max(1, m["all_time_pnl"]))) + 8 * pct_rank(month_values, m["pnl_30d"])
        pos_month = m.get("positive_month_ratio")
        concentration = m.get("top_win_concentration")
        consistency = 8 * (pos_month if pos_month is not None else 0.35)
        consistency += 7 * pct_rank(sharpe_values, m.get("sharpe_like") or -10)
        consistency += 5 * (1 - clamp(concentration if concentration is not None else 0.55))
        dd = m.get("max_drawdown_pct_proxy")
        lev = m.get("current_effective_leverage")
        risk = 10 * (1 - clamp((dd if dd is not None else 0.7) / 1.0))
        risk += 7 * (1 - clamp((lev if lev is not None else 2.0) / 8.0))
        risk += 3 if not m.get("liquidation_tagged_fills") else 0
        longevity = 15 * clamp(m.get("history_days", 0) / 730)
        transparency = 4 if m.get("display_name") else 1
        transparency += 1 if m.get("role") == "user" else 0
        freq = m.get("fills_per_day") or 0
        actionability = 5 * clamp(m.get("pnl_30d", 0) / max(1, m["account_value"]) + 0.2, 0, 1)
        actionability += 5 * (1 - clamp(max(0, freq - 100) / 400))
        actionability += 5 * (1 - clamp(m.get("market_concentration_pct") or 0.6))
        m["score_profitability"] = round(profitability, 1)
        m["score_consistency"] = round(consistency, 1)
        m["score_risk_management"] = round(risk, 1)
        m["score_longevity"] = round(longevity, 1)
        m["score_transparency"] = round(transparency, 1)
        m["score_actionability"] = round(actionability, 1)
        m["overall_score"] = round(profitability + consistency + risk + longevity + transparency + actionability, 1)


async def main():
    async with httpx.AsyncClient(timeout=45, headers={"User-Agent": "purp-research/1.0"}) as client:
        leaderboard = (await client.get(LEADERBOARD)).json()
        rows = leaderboard["leaderboardRows"]
        candidates = select_candidates(rows)
        sem = asyncio.Semaphore(6)
        details = await asyncio.gather(*(base_detail(client, sem, row) for row in candidates))
        detail_map = dict(details)

        base_metrics = []
        for row in candidates:
            address = row["ethAddress"].lower()
            w = windows(row)
            detail = detail_map[address]
            metric = {
                "address": address, "display_name": row.get("displayName"),
                "account_value": f(row["accountValue"]),
                "pnl_1d": f(w["day"]["pnl"]), "pnl_7d": f(w["week"]["pnl"]),
                "pnl_30d": f(w["month"]["pnl"]), "all_time_pnl": f(w["allTime"]["pnl"]),
                "roi_1d": f(w["day"]["roi"]), "roi_7d": f(w["week"]["roi"]),
                "roi_30d": f(w["month"]["roi"]), "lifetime_roi": f(w["allTime"]["roi"]),
                "volume_30d": f(w["month"]["vlm"]), "volume_all_time": f(w["allTime"]["vlm"]),
                "role": "unqueried", "source_snapshot_utc": AS_OF.isoformat(),
            }
            metric.update(portfolio_metrics(detail["portfolio"]))
            metric.update(current_risk_metrics(detail["state"]))
            base_metrics.append(metric)

        base_metrics.sort(key=lambda m: (
            (m.get("sharpe_like") or -10) + 2 * (m.get("positive_month_ratio") or 0),
            m["all_time_pnl"],
        ), reverse=True)
        detail_set = base_metrics[:DETAIL_CANDIDATES]
        ROOT.mkdir(parents=True, exist_ok=True)
        (ROOT / "base_checkpoint.json").write_text(
            json.dumps(base_metrics, indent=2, default=str), encoding="utf-8"
        )
        fill_sem = asyncio.Semaphore(4)
        fill_results = await asyncio.gather(*(fetch_fills(client, fill_sem, m["address"]) for m in detail_set))
        for metric, fills in zip(detail_set, fill_results):
            metric.update(fill_metrics(fills))
            metric["style_proxy"] = style(metric)
        for metric in base_metrics[DETAIL_CANDIDATES:]:
            metric["style_proxy"] = "not classified (fills not collected)"

        score_wallets(base_metrics)
        ranked = sorted(base_metrics, key=lambda m: m["overall_score"], reverse=True)
        # Vault role is queried only for finalists to respect the high endpoint weight.
        role_sem = asyncio.Semaphore(2)
        async def get_role(metric):
            async with role_sem:
                try:
                    role = await post(client, {"type": "userRole", "user": metric["address"]})
                    await asyncio.sleep(0.6)
                    return role.get("role", "unknown") if isinstance(role, dict) else "unknown"
                except Exception:
                    return "unavailable"
        roles = await asyncio.gather(*(get_role(m) for m in ranked[:30]))
        for metric, role in zip(ranked[:30], roles): metric["role"] = role
        ranked = [m for m in ranked if m.get("role") not in {"vault", "agent", "missing"}]
        ranked = sorted(ranked, key=lambda m: m["overall_score"], reverse=True)
        for index, metric in enumerate(ranked, 1): metric["rank"] = index

    ROOT.mkdir(parents=True, exist_ok=True)
    (ROOT / "wallet_metrics.json").write_text(json.dumps(ranked, indent=2, default=str), encoding="utf-8")
    fields = [
        "rank", "address", "display_name", "role", "overall_score", "score_profitability",
        "score_consistency", "score_risk_management", "score_longevity", "score_transparency",
        "score_actionability", "account_value", "all_time_pnl", "pnl_1d", "pnl_7d", "pnl_30d",
        "pnl_90d", "pnl_1y", "lifetime_roi", "sharpe_like", "max_drawdown_usd_proxy",
        "max_drawdown_pct_proxy", "positive_month_ratio", "history_days", "realizing_fill_win_rate",
        "average_winner_usd", "average_loser_usd", "profit_factor_fill_proxy",
        "largest_losing_fill_usd", "top_win_concentration", "fills_per_day",
        "median_completed_position_hours", "current_effective_leverage", "current_max_configured_leverage",
        "current_margin_usage_pct", "current_unrealized_pnl", "preferred_markets", "long_notional_pct",
        "taker_ratio", "liquidation_tagged_fills", "style_proxy", "source_snapshot_utc",
    ]
    with (ROOT / "top100.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for metric in ranked[:100]:
            row = dict(metric); row["preferred_markets"] = "|".join(metric.get("preferred_markets") or [])
            writer.writerow(row)
    print(json.dumps({"leaderboard_rows": len(rows), "candidates": len(candidates), "ranked_users": len(ranked), "as_of": AS_OF.isoformat()}))


if __name__ == "__main__":
    asyncio.run(main())
