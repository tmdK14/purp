"use client";

import { useRouter } from "next/navigation";
import type { Opportunity } from "@/lib/types";
import { fmtFunding, fmtPct, fmtPrice, fmtUsd } from "@/lib/format";
import { TokenAvatar } from "./token-avatar";
import { scoreColor } from "./score-badge";

const RISK_CHIP: Record<string, string> = {
  Low: "text-emerald-400/90 bg-emerald-500/10",
  Medium: "text-amber-400/90 bg-amber-500/10",
  High: "text-rose-400/90 bg-rose-500/10",
  Unknown: "text-muted bg-white/5",
};

function chg(v: number | null) {
  if (v == null) return "text-muted";
  return v >= 0 ? "text-emerald-400/90" : "text-rose-400/90";
}

// Column visibility ramps up with width — mobile stays a tight 4-column list,
// desktop fills in like a full Dexscreener row.
const TH = "whitespace-nowrap px-3 py-2 font-medium first:pl-4 last:pr-4";
const TD = "whitespace-nowrap px-3 py-2.5 tabular-nums first:pl-4 last:pr-4";

export function FeedTable({ rows }: { rows: Opportunity[] }) {
  const router = useRouter();

  return (
    <div className="max-h-[calc(100vh-11rem)] overflow-auto rounded-xl border border-edge">
      <table className="w-full border-collapse text-[13px]">
        <thead className="sticky top-0 z-10 bg-panel/95 text-left text-[11px] uppercase tracking-wide text-muted backdrop-blur">
          <tr className="shadow-[inset_0_-1px_0_theme(colors.edge)]">
            <th className={`${TH} text-right`}>#</th>
            <th className={TH}>Token</th>
            <th className={`${TH} text-right`}>Price</th>
            <th className={`${TH} text-right`}>24h</th>
            <th className={`${TH} hidden text-right sm:table-cell`}>OI Δ</th>
            <th className={`${TH} hidden text-right md:table-cell`}>Volume</th>
            <th className={`${TH} hidden text-right md:table-cell`}>OI</th>
            <th className={`${TH} hidden text-right lg:table-cell`}>Funding</th>
            <th className={`${TH} hidden text-right lg:table-cell`}>Spread</th>
            <th className={`${TH} text-right`}>Opp</th>
            <th className={`${TH} hidden text-right sm:table-cell`}>Qual</th>
            <th className={`${TH} hidden md:table-cell`}>Risk</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((o) => (
            <tr
              key={o.market_id}
              onClick={() =>
                router.push(`/markets/detail?id=${encodeURIComponent(o.market_id)}`)
              }
              className="cursor-pointer border-b border-edge/70 last:border-0 hover:bg-white/[0.025]"
            >
              <td className={`${TD} text-right text-xs text-muted`}>{o.rank}</td>
              <td className={TD}>
                <div className="flex items-center gap-2.5">
                  <TokenAvatar asset={o.base_asset} />
                  <div className="min-w-0 leading-tight">
                    <div className="font-medium text-ink">{o.symbol}</div>
                    <div className="text-[11px] text-muted">{o.venue}</div>
                  </div>
                </div>
              </td>
              <td className={`${TD} text-right text-ink`}>{fmtPrice(o.price)}</td>
              <td className={`${TD} text-right ${chg(o.price_change_24h)}`}>
                {fmtPct(o.price_change_24h)}
              </td>
              <td className={`${TD} hidden text-right sm:table-cell ${chg(o.oi_change_pct)}`}>
                {o.oi_change_pct == null ? "—" : fmtPct(o.oi_change_pct, 1)}
              </td>
              <td className={`${TD} hidden text-right text-muted md:table-cell`}>
                {fmtUsd(o.volume_24h)}
              </td>
              <td className={`${TD} hidden text-right text-muted md:table-cell`}>
                {fmtUsd(o.open_interest_usd)}
              </td>
              <td className={`${TD} hidden text-right lg:table-cell ${chg(o.funding_rate)}`}>
                {fmtFunding(o.funding_rate)}
              </td>
              <td className={`${TD} hidden text-right text-muted lg:table-cell`}>
                {o.spread_bps == null ? "—" : o.spread_bps.toFixed(1)}
              </td>
              <td className={`${TD} text-right font-medium ${scoreColor(o.interest_score)}`}>
                {o.interest_score == null ? "—" : Math.round(o.interest_score)}
              </td>
              <td className={`${TD} hidden text-right sm:table-cell ${scoreColor(o.quality_score)}`}>
                {o.quality_score == null ? "—" : Math.round(o.quality_score)}
              </td>
              <td className={`${TD} hidden md:table-cell`}>
                <span
                  className={`rounded px-1.5 py-0.5 text-[10px] font-medium uppercase ${
                    RISK_CHIP[o.risk_level] ?? RISK_CHIP.Unknown
                  }`}
                >
                  {o.risk_level}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
