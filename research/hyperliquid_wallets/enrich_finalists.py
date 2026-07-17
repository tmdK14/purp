"""Select monitoring finalists and add bounded funding/transfer evidence."""
from __future__ import annotations

import asyncio
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
INFO = "https://api.hyperliquid.xyz/info"


def f(value):
    try: return float(value)
    except (TypeError, ValueError): return 0.0


def conviction_score(m):
    score = m["overall_score"]
    if m["pnl_30d"] > 0: score += 5
    if m["pnl_7d"] > 0: score += 2
    if (m.get("positive_month_ratio") or 0) >= 0.55: score += 4
    if (m.get("sharpe_like") or -10) >= 1: score += 4
    dd = m.get("max_drawdown_pct_proxy")
    if dd is not None: score -= max(0, dd - 0.5) * 8
    freq = m.get("fills_per_day")
    if freq is not None and freq > 500: score -= min(18, 4 + 4 * __import__("math").log10(freq / 500))
    concentration = m.get("top_win_concentration")
    if concentration is not None and concentration > 0.5: score -= 8 * concentration
    if m.get("role") not in {"user", "unqueried"}: score -= 30
    return round(score, 2)


async def post(client, body):
    for delay in (0, 2, 5, 12):
        if delay: await asyncio.sleep(delay)
        response = await client.post(INFO, json=body)
        if response.status_code == 200: return response.json()
    return []


async def enrich(client, sem, metric):
    address = metric["address"]
    start = int((time.time() - 365 * 86400) * 1000)
    async with sem:
        funding, ledger = await asyncio.gather(
            post(client, {"type": "userFunding", "user": address, "startTime": start}),
            post(client, {"type": "userNonFundingLedgerUpdates", "user": address, "startTime": start}),
        )
        await asyncio.sleep(0.5)
    funding_values = [f((item.get("delta") or {}).get("usdc")) for item in funding]
    counterparties = Counter()
    cashflows = 0.0
    flow_events = 0
    for item in ledger:
        d = item.get("delta") or {}
        source = str(d.get("user") or "").lower()
        destination = str(d.get("destination") or "").lower()
        if source and source != address: counterparties[source] += 1
        if destination and destination != address: counterparties[destination] += 1
        kind = d.get("type")
        usdc = f(d.get("usdc"))
        if kind == "deposit": cashflows += usdc; flow_events += 1
        elif kind == "withdraw": cashflows -= usdc + f(d.get("fee")); flow_events += 1
        elif kind == "internalTransfer":
            if destination == address: cashflows += usdc
            elif source == address: cashflows -= usdc + f(d.get("fee"))
            flow_events += 1
    return {
        "funding_observations": len(funding), "funding_sample_capped": len(funding) >= 500,
        "funding_net_usd_observed": sum(funding_values),
        "funding_paid_usd_observed": -sum(v for v in funding_values if v < 0),
        "funding_received_usd_observed": sum(v for v in funding_values if v > 0),
        "ledger_observations": len(ledger), "ledger_sample_capped": len(ledger) >= 500,
        "net_external_cashflow_observed": cashflows, "external_cashflow_events_observed": flow_events,
        "top_transfer_counterparties": counterparties.most_common(8),
    }


async def main():
    metrics = json.loads((ROOT / "wallet_metrics.json").read_text(encoding="utf-8"))
    eligible = [m for m in metrics if m["pnl_30d"] > 0 and m["all_time_pnl"] > 0]
    for m in eligible: m["conviction_score"] = conviction_score(m)
    finalists = sorted(eligible, key=lambda m: m["conviction_score"], reverse=True)[:20]
    async with httpx.AsyncClient(timeout=45, headers={"User-Agent": "purp-research/1.0"}) as client:
        sem = asyncio.Semaphore(3)
        enriched = await asyncio.gather(*(enrich(client, sem, m) for m in finalists))
    for metric, extra in zip(finalists, enriched): metric.update(extra)

    # Relationships are evidence only when the same transfer counterparty appears
    # for multiple finalists. A shared counterparty is not proof of common control.
    shared = defaultdict(list)
    for m in finalists:
        for address, count in m["top_transfer_counterparties"]:
            shared[address].append({"wallet": m["address"], "events": count})
    clusters = {k: v for k, v in shared.items() if len(v) >= 2}
    (ROOT / "top20_enriched.json").write_text(json.dumps(finalists, indent=2), encoding="utf-8")
    (ROOT / "relationship_candidates.json").write_text(json.dumps(clusters, indent=2), encoding="utf-8")
    print(json.dumps({"finalists": len(finalists), "shared_counterparties": len(clusters)}))


if __name__ == "__main__": asyncio.run(main())
