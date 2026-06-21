"use client";

import Link from "next/link";
import type { MarketRow } from "@/lib/types";
import { fmtFunding, fmtNum, fmtPct, fmtPrice, fmtUsd } from "@/lib/format";
import { ScoreBadge } from "./score-badge";
import { StatusTags } from "./status-tags";

const COLS = [
  "#",
  "Market",
  "Exchange",
  "Quality",
  "Interest",
  "Price",
  "24h",
  "Volume",
  "OI",
  "OI Δ",
  "Funding",
  "Spread",
  "Basis",
  "Tags",
];

export function MarketTable({ rows }: { rows: MarketRow[] }) {
  if (!rows.length) {
    return (
      <div className="rounded-lg border border-edge bg-card p-10 text-center text-muted">
        No markets match the current filters. Try lowering the score thresholds or hit
        “Refresh data” to run the collector.
      </div>
    );
  }

  return (
    <div className="max-h-[calc(100vh-7.5rem)] overflow-auto rounded-lg border border-edge">
      <table className="w-full border-collapse text-sm">
        <thead className="sticky top-0 z-20 bg-panel text-xs uppercase tracking-wide text-muted">
          <tr>
            {COLS.map((c) => (
              <th
                key={c}
                className="whitespace-nowrap px-2 py-2 text-left font-medium shadow-[inset_0_-1px_0_#1b222b]"
              >
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.market_id}
              className="border-b border-edge hover:bg-card"
            >
              <td className="px-2 py-2 text-muted tabular-nums">{r.rank}</td>
              <td className="px-2 py-2">
                <Link
                  href={`/markets/detail?id=${encodeURIComponent(r.market_id)}`}
                  className="font-medium text-ink hover:text-accent"
                >
                  {r.symbol}
                </Link>
                <div className="text-[11px] text-muted">{r.base_asset}-PERP</div>
              </td>
              <td className="whitespace-nowrap px-2 py-2 text-muted">{r.venue}</td>
              <td className="px-2 py-2">
                <ScoreBadge score={r.quality_score} label="Market quality" />
              </td>
              <td className="px-2 py-2">
                <ScoreBadge score={r.interest_score} label="Opportunity / interest" />
              </td>
              <td className="px-2 py-2 tabular-nums">{fmtPrice(r.price)}</td>
              <td
                className={`px-2 py-2 tabular-nums ${
                  (r.price_change_24h ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtPct(r.price_change_24h)}
              </td>
              <td className="px-2 py-2 tabular-nums text-muted">{fmtUsd(r.volume_24h)}</td>
              <td className="px-2 py-2 tabular-nums text-muted">
                {fmtUsd(r.open_interest_usd)}
              </td>
              <td
                className={`px-2 py-2 tabular-nums ${
                  (r.oi_change_pct ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {r.oi_change_pct == null ? "—" : fmtPct(r.oi_change_pct, 1)}
              </td>
              <td
                className={`px-2 py-2 tabular-nums ${
                  (r.funding_rate ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"
                }`}
              >
                {fmtFunding(r.funding_rate)}
              </td>
              <td className="px-2 py-2 tabular-nums text-muted">
                {fmtNum(r.spread_bps, 2)}
              </td>
              <td className="px-2 py-2 tabular-nums text-muted">{fmtNum(r.basis_bps, 1)}</td>
              <td className="w-[150px] min-w-[150px] px-2 py-2 align-top">
                <StatusTags tags={r.status_tags} max={2} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
