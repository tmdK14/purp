"use client";

import { useRouter } from "next/navigation";
import type { Opportunity } from "@/lib/types";
import { fmtFunding, fmtPct, fmtPrice, fmtUsd } from "@/lib/format";
import { TokenAvatar } from "./token-avatar";
import { scoreColor } from "./score-badge";

// One sentence, plain numbers, no hype — shown on hover over the Score header.
export const SCORE_TIP =
  "Cross-sectional rank of how much is happening in this market now: OI change, volume, funding, basis and volatility. Higher means more activity.";

function chg(v: number | null) {
  if (v == null) return "text-muted";
  return v >= 0 ? "text-emerald-400/90" : "text-rose-400/90";
}

const TH = "whitespace-nowrap px-3 py-2 font-medium first:pl-4 last:pr-4";
const TD = "whitespace-nowrap px-3 py-2.5 tabular-nums first:pl-4 last:pr-4";

export function FeedTable({ rows }: { rows: Opportunity[] }) {
  const router = useRouter();

  return (
    <div className="h-full overflow-auto rounded-xl border border-edge">
      <table className="w-full border-collapse text-[13px]">
        <thead className="sticky top-0 z-10 bg-panel/95 text-left text-[11px] uppercase tracking-wide text-muted backdrop-blur">
          <tr className="shadow-[inset_0_-1px_0_theme(colors.edge)]">
            <th className={`${TH} text-right`}>#</th>
            <th className={TH}>Token</th>
            <th className={`${TH} text-right`}>Price</th>
            <th className={`${TH} text-right`}>24h</th>
            <th className={`${TH} hidden text-right md:table-cell`}>Volume</th>
            <th className={`${TH} hidden text-right md:table-cell`}>OI</th>
            <th className={`${TH} hidden text-right md:table-cell`}>Funding</th>
            <th className={`${TH} cursor-help text-right text-ink`} title={SCORE_TIP}>
              Score
            </th>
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
              <td className={`${TD} hidden text-right text-muted md:table-cell`}>
                {fmtUsd(o.volume_24h)}
              </td>
              <td className={`${TD} hidden text-right text-muted md:table-cell`}>
                {fmtUsd(o.open_interest_usd)}
              </td>
              <td className={`${TD} hidden text-right md:table-cell ${chg(o.funding_rate)}`}>
                {fmtFunding(o.funding_rate)}
              </td>
              <td
                className={`${TD} text-right text-[15px] font-semibold ${scoreColor(o.interest_score)}`}
              >
                {o.interest_score == null ? "·" : Math.round(o.interest_score)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
