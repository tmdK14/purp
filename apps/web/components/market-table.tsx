"use client";

import { useRouter } from "next/navigation";
import type { MarketRow } from "@/lib/types";
import { fmtFunding, fmtNum, fmtPct, fmtPrice, fmtUsd } from "@/lib/format";
import { scoreColor } from "./score-badge";
import { StatusTags } from "./status-tags";
import { TokenAvatar } from "./token-avatar";

const TH = "whitespace-nowrap px-3 py-2 font-medium first:pl-4 last:pr-4";
const TD = "whitespace-nowrap px-3 py-2.5 tabular-nums first:pl-4 last:pr-4";

function chg(v: number | null) {
  if (v == null) return "text-muted";
  return v >= 0 ? "text-emerald-400/90" : "text-rose-400/90";
}

export function MarketTable({ rows }: { rows: MarketRow[] }) {
  const router = useRouter();

  if (!rows.length) {
    return (
      <div className="rounded-xl border border-edge bg-card p-10 text-center text-sm text-muted">
        No markets match the current filters. Try lowering the score thresholds or hit
        “Refresh data” to run the collector.
      </div>
    );
  }

  return (
    <div className="max-h-[calc(100vh-7.5rem)] overflow-auto rounded-xl border border-edge">
      <table className="w-full border-collapse text-[13px]">
        <thead className="sticky top-0 z-20 bg-panel/95 text-left text-[11px] uppercase tracking-wide text-muted backdrop-blur">
          <tr className="shadow-[inset_0_-1px_0_theme(colors.edge)]">
            <th className={`${TH} text-right`}>#</th>
            <th className={TH}>Market</th>
            <th className={`${TH} text-right`}>Qual</th>
            <th className={`${TH} text-right`}>Opp</th>
            <th className={`${TH} text-right`}>Price</th>
            <th className={`${TH} text-right`}>24h</th>
            <th className={`${TH} text-right`}>Volume</th>
            <th className={`${TH} text-right`}>OI</th>
            <th className={`${TH} text-right`}>OI Δ</th>
            <th className={`${TH} text-right`}>Funding</th>
            <th className={`${TH} text-right`}>Spread</th>
            <th className={`${TH} text-right`}>Basis</th>
            <th className={TH}>Tags</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.market_id}
              onClick={() =>
                router.push(`/markets/detail?id=${encodeURIComponent(r.market_id)}`)
              }
              className="cursor-pointer border-b border-edge/70 last:border-0 hover:bg-white/[0.025]"
            >
              <td className={`${TD} text-right text-xs text-muted`}>{r.rank}</td>
              <td className={TD}>
                <div className="flex items-center gap-2.5">
                  <TokenAvatar asset={r.base_asset} />
                  <div className="leading-tight">
                    <div className="font-medium text-ink">{r.symbol}</div>
                    <div className="text-[11px] text-muted">{r.venue}</div>
                  </div>
                </div>
              </td>
              <td className={`${TD} text-right ${scoreColor(r.quality_score)}`}>
                {r.quality_score == null ? "·" : Math.round(r.quality_score)}
              </td>
              <td className={`${TD} text-right ${scoreColor(r.interest_score)}`}>
                {r.interest_score == null ? "·" : Math.round(r.interest_score)}
              </td>
              <td className={`${TD} text-right text-ink`}>{fmtPrice(r.price)}</td>
              <td className={`${TD} text-right ${chg(r.price_change_24h)}`}>
                {fmtPct(r.price_change_24h)}
              </td>
              <td className={`${TD} text-right text-muted`}>{fmtUsd(r.volume_24h)}</td>
              <td className={`${TD} text-right text-muted`}>{fmtUsd(r.open_interest_usd)}</td>
              <td className={`${TD} text-right ${chg(r.oi_change_pct)}`}>
                {r.oi_change_pct == null ? "·" : fmtPct(r.oi_change_pct, 1)}
              </td>
              <td className={`${TD} text-right ${chg(r.funding_rate)}`}>
                {fmtFunding(r.funding_rate)}
              </td>
              <td className={`${TD} text-right text-muted`}>{fmtNum(r.spread_bps, 2)}</td>
              <td className={`${TD} text-right text-muted`}>{fmtNum(r.basis_bps, 1)}</td>
              <td className="w-[150px] min-w-[150px] px-3 py-2.5 align-middle last:pr-4">
                <StatusTags tags={r.status_tags} max={2} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
