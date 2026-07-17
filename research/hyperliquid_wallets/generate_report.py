"""Generate the point-in-time Hyperliquid wallet intelligence report.

Inputs are produced by collect_and_score.py and enrich_finalists.py.  The
output is deliberately explicit about bounded API samples and proxy metrics.
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parent
AS_OF = "2026-07-17 10:56 UTC"


IDENTITIES = {
    "0x023a3d058020fb76cca98f01b3c48c8938a22355": {
        "alias": "Auros (externally attributed)",
        "type": "fund / market maker",
        "verification": "Attributed by Lookonchain; not verified from an Auros-controlled page",
        "reputation": "Likely market maker",
        "source": "https://www.lookonchain.com/feeds/56641",
    },
    "0x2d23b731e5f04996a2dfdbe434c7d922afdb5e00": {
        "alias": "0xguni.eth / thank you JEFF",
        "type": "pseudonymous trader",
        "verification": "ENS/display-name linkage; natural-person identity unverified",
        "reputation": "Retail whale / low evidence",
        "source": "https://etherscan.io/address/0x2d23b731e5f04996a2dfdbe434c7d922afdb5e00",
    },
    "0x523852be2db1a76a0e088ecbff32e849544054e5": {
        "alias": "perpfumbler",
        "type": "pseudonymous trader",
        "verification": "Public dashboard label; natural-person identity unverified",
        "reputation": "Mixed / insufficient evidence",
        "source": "https://hyprswarm.com/top-traders/",
    },
}


def money(v):
    if v is None:
        return "N/A"
    sign = "-" if v < 0 else ""
    x = abs(float(v))
    if x >= 1e9:
        return f"{sign}${x/1e9:.2f}b"
    if x >= 1e6:
        return f"{sign}${x/1e6:.2f}m"
    if x >= 1e3:
        return f"{sign}${x/1e3:.1f}k"
    return f"{sign}${x:.0f}"


def pct(v, ratio=True):
    if v is None:
        return "N/A"
    return f"{float(v) * (100 if ratio else 1):.1f}%"


def num(v, digits=2):
    return "N/A" if v is None else f"{float(v):.{digits}f}"


def short_addr(a):
    return f"{a[:6]}…{a[-4:]}"


def alias(row):
    ident = IDENTITIES.get(row["address"], {})
    return ident.get("alias") or row.get("display_name") or "Anonymous"


def risk_flags(r):
    flags = []
    if (r.get("max_drawdown_pct_proxy") or 0) > 0.75:
        flags.append("high DD proxy")
    if (r.get("top_win_concentration") or 0) > 0.35:
        flags.append("concentrated wins")
    if (r.get("current_effective_leverage") or 0) > 5:
        flags.append("high current leverage")
    if (r.get("liquidation_tagged_fills") or 0) > 0:
        flags.append("liquidation-tagged fill")
    if r.get("fills_capped"):
        flags.append("fills capped")
    return ", ".join(flags) or "none observed in bounded sample"


def edge_text(r):
    markets = ", ".join((r.get("preferred_markets") or [])[:3]) or "unresolved markets"
    style = r.get("style_proxy") or "unclassified"
    if (r.get("fills_per_day") or 0) > 1000:
        return f"Automated execution/market-making signal in {markets}; {style}."
    if (r.get("sharpe_like") or 0) >= 2.5 and (r.get("max_drawdown_pct_proxy") or 9) < .5:
        return f"Strong return regularity with contained observed drawdown; {style} in {markets}."
    if (r.get("pnl_30d") or 0) > 1_000_000:
        return f"Recent directional/rotation edge in {markets}; {style}."
    return f"Repeated profitability across the observed history; {style} in {markets}."


def sustainability(r):
    months = r.get("observed_months") or 0
    pos = r.get("positive_month_ratio")
    conc = r.get("top_win_concentration")
    if months >= 18 and (pos or 0) >= .58 and (conc is None or conc < .25):
        return "Moderate-to-high evidence of repeatability, subject to deposits and regime change."
    if months >= 12 and (conc is None or conc < .4):
        return "Moderate evidence; needs forward validation and trade reconstruction."
    return "Low-to-moderate evidence; sample limitations or concentrated gains require caution."


def monitor_reason(r):
    if (r.get("fills_per_day") or 0) > 1000:
        return "Useful as a liquidity/flow-regime sensor; poor blind-copy candidate."
    if (r.get("current_effective_leverage") or 0) > 5:
        return "Useful for liquidation and crowded-position surveillance."
    return "Useful as an input to consensus, divergence and risk-regime signals; never a standalone order trigger."


def memo(r):
    return f"{edge_text(r)} {sustainability(r)} Main risks: {risk_flags(r)}. {monitor_reason(r)}"


def cohort_score(r, kind):
    fp = r.get("fills_per_day") or 0
    hold = r.get("median_completed_position_hours")
    dd = r.get("max_drawdown_pct_proxy") or 5
    lev = r.get("current_effective_leverage") or 0
    conc = r.get("top_win_concentration") if r.get("top_win_concentration") is not None else .5
    if kind == "momentum":
        return (max(r.get("pnl_7d") or 0, 0) / 1e6 * 2 + max(r.get("pnl_30d") or 0, 0) / 1e6 + min(fp, 500) / 100 + abs((r.get("long_notional_pct") or .5) - .5) * 3)
    if kind == "swing":
        return (r["overall_score"] + min((hold or 0) / 24, 20) - min(fp, 100) / 8) if hold is not None and hold >= 12 else -999
    if kind == "hft":
        return math.log10(fp + 1) * 20 + (r.get("score_profitability") or 0)
    if kind == "safe":
        return (r.get("score_risk_management") or 0) * 3 + (r.get("score_consistency") or 0) * 2 - dd * 10 - lev
    if kind == "risk_reward":
        return math.log10(max(r.get("all_time_pnl") or 1, 1)) * 5 + min(dd, 3) * 15 + min(lev, 20) + conc * 10
    if kind == "hidden":
        known_penalty = 30 if (r.get("display_name") or r["address"] in IDENTITIES) else 0
        size_penalty = max(math.log10(max(r.get("account_value") or 1, 1)) - 6.5, 0) * 12
        return r["overall_score"] + (r.get("sharpe_like") or 0) * 3 - known_penalty - size_penalty
    raise ValueError(kind)


def cohort(rows, kind):
    eligible = [r for r in rows if (r.get("all_time_pnl") or 0) > 0]
    if kind in {"swing", "hft"}:
        eligible = [r for r in eligible if r.get("fills_observed")]
    return sorted(eligible, key=lambda r: cohort_score(r, kind), reverse=True)[:20]


def cohort_table(name, rows, definition):
    out = [f"### {name}\n", f"{definition} Category membership is a research proxy and lists may overlap.\n",
           "| # | Wallet | Alias | Score | 30d PnL [LB] | DD proxy [PORT] | Style [FILLS] | Concise investment memo |",
           "|---:|---|---|---:|---:|---:|---|---|"]
    for i, r in enumerate(rows, 1):
        text = memo(r).replace("|", "/")
        out.append(f"| {i} | `{r['address']}` | {alias(r)} | {r['overall_score']:.1f} | {money(r.get('pnl_30d'))} | {pct(r.get('max_drawdown_pct_proxy'))} | {r.get('style_proxy') or 'N/A'} | {text} |")
    return "\n".join(out)


def main():
    rows = json.loads((ROOT / "wallet_metrics.json").read_text())
    finalists = json.loads((ROOT / "top20_enriched.json").read_text())
    final_by_addr = {r["address"]: r for r in finalists}
    cohorts = {k: cohort(rows, k) for k in ["momentum", "swing", "hft", "safe", "risk_reward", "hidden"]}
    (ROOT / "cohorts.json").write_text(json.dumps({k: [r["address"] for r in v] for k, v in cohorts.items()}, indent=2))

    lines = [
        "# Hyperliquid Trader Wallet Intelligence",
        "",
        f"**Point-in-time research snapshot:** {AS_OF}  ",
        "**Universe:** 40,405 official leaderboard records; 180 passed the liquidity/profitability screen; 100 ranked below.  ",
        "**Purpose:** professional risk intelligence and monitoring—not an instruction to copy trades.",
        "",
        "## Executive conclusion",
        "",
        "The strongest public evidence supports using profitable wallets as *signals*, not as autonomous copy targets. Public data is delayed/bounded, deposits distort ROI and drawdown proxies, and high-frequency leaders often reflect market making rather than directional skill. The highest-conviction monitoring set therefore rewards multi-period profitability, longevity, low concentration and observed risk control; it penalizes opaque identity, severe drawdown and uncopyable execution.",
        "",
        "The screen found three broad archetypes: (1) slower repeatable swing/position accounts, which are most actionable; (2) directional macro/RWA traders active in HIP-3 markets; and (3) automated high-frequency or market-making accounts, which are valuable flow sensors but poor copy candidates. No finalist has reliable public evidence of being AI-driven. Claims about strategy intent are inference unless explicitly sourced.",
        "",
        "## Evidence standard and source map",
        "",
        "| Code | Source | What it supports | Limitation |",
        "|---|---|---|---|",
        "| LB | [Official Hyperliquid leaderboard](https://stats-data.hyperliquid.xyz/Mainnet/leaderboard) | Account value; 1d/7d/30d/all-time PnL, ROI and volume | Snapshot; all-time PnL is not a realized/unrealized decomposition |",
        "| PORT | [Official `portfolio` API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) | Cumulative PnL histories used for 90d/1y, volatility and drawdown proxies | Deposits/withdrawals make equity-based percentages approximate |",
        "| STATE | [Official `clearinghouseState` API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) | Current positions, unrealized PnL, margin and effective leverage | Point-in-time only; flat accounts return no historical leverage |",
        "| FILLS | [Official `userFills` API](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) | Latest fills: realizing-fill win rate, payoff, fees, direction, markets and duration proxies | Maximum 2,000 recent fills; not lifetime trade reconstruction |",
        "| FUND/LEDGER | [Official funding and ledger APIs](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) | Latest funding and transfer observations for finalists | Each bounded at 500; shared counterparty is not proof of control |",
        "| EXT | Public explorers/dashboards and cited articles | Alias, attribution or additional context | Secondary evidence; timestamp and methodology may differ |",
        "",
        "All figures in tables carry a source code in the header or are derived from those fields. `N/A` means the public evidence does not support the metric—not zero.",
        "",
        "## Scoring framework",
        "",
        "Overall quality is /100: profitability 20, consistency 20, risk management 20, longevity 20, transparency 10 and actionability 10. The displayed component score below converts each to /10 for comparison. Profitability uses multi-horizon PnL/ROI; consistency uses positive-month share, Sharpe-like regularity and win concentration; risk uses drawdown, leverage, liquidation tags and payoff; longevity uses observed history; transparency rewards public attribution and sufficient samples; actionability penalizes HFT, concentration and poor fill coverage. This is a ranking model, not audited performance attribution.",
        "",
        "### Top 20 highest-conviction wallets for real-time monitoring",
        "",
        "| # | Wallet | Alias/type | Overall | P/C/R/L/T/A (/10) | 7d / 30d / 90d / 1y PnL [LB/PORT] | Sharpe-like [PORT] | DD proxy [PORT] | Win / PF [FILLS] | Why monitor |",
        "|---:|---|---|---:|---|---|---:|---:|---|---|",
    ]
    for i, r in enumerate(finalists, 1):
        ident = IDENTITIES.get(r["address"], {})
        atype = ident.get("type", "anonymous / unverified")
        comps = "/".join(f"{(r.get(k) or 0)/2:.1f}" for k in ["score_profitability", "score_consistency", "score_risk_management", "score_longevity", "score_transparency", "score_actionability"])
        winpf = f"{pct(r.get('realizing_fill_win_rate'))} / {num(r.get('profit_factor_fill_proxy'))}"
        pnl = " / ".join(money(r.get(k)) for k in ["pnl_7d", "pnl_30d", "pnl_90d", "pnl_1y"])
        lines.append(f"| {i} | `{r['address']}` | {alias(r)}; {atype} | {r.get('conviction_score', r['overall_score']):.1f} | {comps} | {pnl} | {num(r.get('sharpe_like'))} | {pct(r.get('max_drawdown_pct_proxy'))} | {winpf} | {monitor_reason(r)} |")

    lines += ["", "### High-conviction investment memos", ""]
    for i, r in enumerate(finalists, 1):
        ident = IDENTITIES.get(r["address"], {})
        identity = f"{alias(r)}; {ident.get('verification', 'anonymous; no independently verified public identity located')}"
        funding = final_by_addr[r["address"]]
        lines += [
            f"#### {i}. `{r['address']}` — {alias(r)}",
            "",
            f"**Identity/reputation:** {identity}. Community classification: {ident.get('reputation', 'insufficient public discussion to classify')}. **Observed profile:** {r.get('style_proxy') or 'N/A'}, preferred markets {', '.join(r.get('preferred_markets') or []) or 'N/A'}, recent bounded fill rate {num(r.get('fills_per_day'),1)}/day, long/short notional {pct(r.get('long_notional_pct'))}/{pct(r.get('short_notional_pct'))}. **Memo:** {memo(r)} **Funding sample:** net {money(funding.get('funding_net_usd_observed'))} across {funding.get('funding_observations', 0)} observations; this is sample-bounded and not lifetime funding.",
            "",
        ]

    lines += ["## Top 100 ranked by overall quality", "",
              "The address is the stable identifier. Realized PnL and unrealized PnL cannot be fully decomposed historically from the leaderboard; `current U-PnL` is the STATE snapshot and `all-time PnL` is the official LB field.", "",
              "| Rank | Wallet | Alias | Score /100 | 30d [LB] | 90d [PORT] | 1y [PORT] | All-time [LB] | Lifetime ROI [LB] | Sharpe-like [PORT] | DD proxy [PORT] | Current U-PnL [STATE] | Style [FILLS] |",
              "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for i, r in enumerate(rows[:100], 1):
        lines.append(f"| {i} | `{r['address']}` | {alias(r)} | {r['overall_score']:.1f} | {money(r.get('pnl_30d'))} | {money(r.get('pnl_90d'))} | {money(r.get('pnl_1y'))} | {money(r.get('all_time_pnl'))} | {pct(r.get('lifetime_roi'))} | {num(r.get('sharpe_like'))} | {pct(r.get('max_drawdown_pct_proxy'))} | {money(r.get('current_unrealized_pnl'))} | {r.get('style_proxy') or 'N/A'} |")

    lines += ["", cohort_table("Top 20 momentum traders", cohorts["momentum"], "Ranks positive recent PnL, directional imbalance and activity; momentum is inferred, not strategy-verified."), "",
              cohort_table("Top 20 swing traders", cohorts["swing"], "Requires observed median completed-position duration of at least 12 hours and rewards lower turnover."), "",
              cohort_table("Top 20 high-frequency traders", cohorts["hft"], "Ranks recent bounded fill-sample rate and profitability. The rate is sample-span activity, not lifetime average."), "",
              cohort_table("Top 20 safest traders", cohorts["safe"], "Rewards risk-management and consistency scores; penalizes drawdown proxy and current leverage."), "",
              cohort_table("Top 20 highest-risk/high-reward traders", cohorts["risk_reward"], "Combines large PnL with drawdown, leverage and concentration risk."), "",
              cohort_table("Top 20 hidden gems", cohorts["hidden"], "Rewards quality and Sharpe-like regularity while penalizing public attribution and very large account size."), ""]

    lines += [
        "## Wallet relationships and cross-platform presence",
        "",
        "The ledger screen produced shared counterparties, but most common addresses are protocol/system endpoints used by unrelated users. They are intentionally excluded from ownership claims. No team-wallet, treasury-wallet or common-control cluster is confirmed. One externally visible lead is `0x6bb9…2d23`, which received HYPE from a [Bybit-labelled hot wallet on HyperEVMScan](https://hyperevmscan.io/address/0x6bb971430554e3af58fbd469bce46ab2359a2d23); this proves a transfer path, **not** that the same trader operates on Bybit. No defensible public linkage to Binance, dYdX, GMX, Jupiter, Drift or Aevo was established for the remaining finalists.",
        "",
        "Copy-trader relationships cannot be proven from similar timestamps alone. Hyperdash describes cohort and copy-score tooling in its [product guide](https://hyperdash.com/learn/best-tools-trading-hyperliquid), but those labels are proprietary secondary analytics. Treat them as discovery leads, not identity evidence.",
        "",
        "## Reputation, attribution and red flags",
        "",
        "Public discussion is sparse for most addresses, so absence of allegations is not a positive reputation signal. `0x023a…2355` is externally attributed to Auros and is best classified as a likely market maker. `0x2d23…5e00` links to `0xguni.eth` and the Hyperliquid display name “thank you JEFF”; reporting about a Hypurr NFT sale provides activity context but not a verified natural identity ([Phemex report](https://phemex.com/news/article/flowdesk-acquires-hypurr-21-for-record-9999-hype-22165)). `0x5238…54e5` appears publicly as perpfumbler on [HyprSwarm](https://hyprswarm.com/top-traders/). `0x8bae…ab6d` has a frozen secondary profile on [ARENA](https://arena.freedomcore.io/wallet/0x8bae3527e5a33fa0cf184f37bc112d071463ab6d/); its historical figures are not substituted for the official snapshot.",
        "",
        "No wallet in this report is affirmatively accused of wash trading, self-trading, insider trading, pump-and-dump activity or Sybil control without transaction-level proof. Red flags are limited to observable proxies: extreme drawdown, concentrated winning fills, liquidation-tagged fills, high current leverage, implausibly high recent execution rate, or bounded history. Automated execution is not itself misconduct. The academic literature finds measurable market-impact and adverse-selection effects on Hyperliquid, reinforcing why delayed copying can underperform the source wallet ([market-impact study](https://arxiv.org/abs/2606.15715)).",
        "",
        "### Community/source coverage audit",
        "",
        "Public Reddit discussion broadly warns that headline leaderboards are not equivalent to copyability ([copyability discussion](https://www.reddit.com/r/hyperliquid1/comments/1umqdqd/), [consistency discussion](https://www.reddit.com/r/hyperliquid1/comments/1uxvh91/)); these are anecdotes, not evidence about a specific finalist. Publicly indexed X, Discord and Telegram material did not provide reproducible wallet-to-identity proof for the anonymous finalists and is therefore not used to manufacture sentiment labels. Dune, Flipside, HyperDash, HyperStats, Dexmetrics, Whale.ag and HypurrScan were used as discovery/cross-check surfaces where accessible, but official LB/API values control when figures conflict. Public code and schemas were cross-checked against [Hyperliquid's GitHub organization](https://github.com/hyperliquid-dex) and official API documentation. This conservative rule intentionally leaves many reputation and cross-platform fields as unknown.",
        "",
        "## Patterns across the strongest traders",
        "",
        "- **Leverage:** there is no defensible historical average/max leverage series in the public endpoints used. Current configured/effective leverage is available only when positions are open. The better risk-managed cohort generally has low or no current exposure at snapshot time; this is not proof of low historical leverage.",
        "- **Sizing:** robust accounts show diversified recent notional and lower top-win concentration. Very large outcomes paired with high drawdown proxies are downgraded even when absolute PnL is exceptional.",
        "- **Markets:** BTC, ETH, SOL and HYPE remain common, while many recent leaders specialize in HIP-3 macro/RWA markets such as gold, silver, oil and equities. That specialization can be edge or regime concentration.",
        "- **Holding period:** actionable swing candidates cluster from multi-hour to multi-day holding periods. Sub-minute/high-thousands-per-day accounts behave more like automation or market making and are unsuitable for naïve mirroring.",
        "- **Execution:** many active leaders are heavily taker-biased; copy latency, slippage and funding can erase apparent edge. Market makers require inventory and fee economics that followers cannot reproduce.",
        "- **Risk control:** positive-month regularity, modest drawdown, low winner concentration and balanced market exposure are more credible than headline ROI. Flat-at-snapshot accounts must still be forward-monitored for leverage changes.",
        "- **Pre-trade signals:** public data does not establish a causal signal that consistently precedes profit. The defensible platform signals are wallet consensus, simultaneous exposure change, divergence between historically independent wallets, leverage escalation, funding/crowding and whether the move survives a latency/slippage simulation.",
        "",
        "## Operational recommendation",
        "",
        "Use the high-conviction set as a surveillance universe. Recompute at least daily, stream position/fill changes where permitted, and require a 60–90 day forward paper-trading validation before any allocation. Gate execution on slippage, market liquidity, leverage, liquidation distance, wallet-consensus independence and per-wallet risk budgets. Market-making/HFT wallets should feed regime and flow alerts only. Never promote a wallet to autonomous copy execution from this snapshot alone.",
        "",
        "## Missing metrics and interpretation rules",
        "",
        "Historical realized vs unrealized PnL, audited trade-level ROI, historical average/max leverage, largest losing *day*, complete liquidation history, lifetime funding, complete open-interest exposure, verified copy-trader counts, and cross-venue positions are not uniformly available from the public data used. Where the report shows a fill win rate, it is the share of realizing fill events with positive closed PnL; it is not a fully reconstructed trade win rate. Largest observed interval loss is available in the underlying JSON, but is not asserted as largest losing day because portfolio sample intervals vary.",
        "",
        "## Reproducibility",
        "",
        "Run `collect_and_score.py`, then `enrich_finalists.py`, then `generate_report.py`. API behavior and leaderboard composition change over time; pin the snapshot when comparing versions. Raw computed metrics are in `wallet_metrics.json`, finalist evidence in `top20_enriched.json`, category membership in `cohorts.json`, and the compact ranking in `top100.csv`.",
    ]

    (ROOT / "REPORT_2026-07-17.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"report_lines": len(lines), "top100": 100, "finalists": len(finalists), "cohorts": {k: len(v) for k, v in cohorts.items()}}, indent=2))


if __name__ == "__main__":
    main()
