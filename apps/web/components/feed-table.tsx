"use client";

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import type { Opportunity } from "@/lib/types";
import type { BestVenueEntry } from "@/lib/types";
import { fmtFundingApr, fmtPct, fmtPrice, fmtUsd } from "@/lib/format";
import { canonicalBaseAsset, feedTradeTarget } from "@/lib/trade-links";
import { TokenAvatar } from "./token-avatar";
import { scoreColor } from "./score-badge";

// Compact trade-routing affordance for a feed row. Routes to the asset's BEST
// venue (batch-resolved once for the whole feed); falls back to the row's own
// venue. Stops propagation so tapping it routes out instead of opening the
// breakdown.
function TradeCell({ row, best }: { row: Opportunity; best?: BestVenueEntry }) {
  const t = feedTradeTarget(row, best);
  if (!t.url) {
    return <span className="text-[11px] text-muted/40">—</span>;
  }
  return (
    <a
      href={t.url}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => e.stopPropagation()}
      title={t.title}
      className="max-w-[10rem] truncate whitespace-nowrap text-[12px] font-medium text-accent hover:underline"
    >
      {t.label} ↗
    </a>
  );
}

// One sentence, plain numbers, no hype — shown on hover over the Score header.
export const SCORE_TIP =
  "Cross-sectional rank of how much is happening in this market now: OI change, volume, funding, basis and volatility. Higher means more activity.";

type SortKey =
  | "price"
  | "price_change_24h"
  | "volume_24h"
  | "open_interest_usd"
  | "annualized_funding"
  | "interest_score";

function chg(v: number | null) {
  if (v == null) return "text-muted";
  return v >= 0 ? "text-emerald-400/90" : "text-rose-400/90";
}

const TH = "whitespace-nowrap px-3 py-2 font-medium first:pl-4 last:pr-4";
const TD = "whitespace-nowrap px-3 py-2.5 tabular-nums first:pl-4 last:pr-4";

export function FeedTable({
  rows,
  sortable = false,
  labelBase = false,
  bestVenues,
}: {
  rows: Opportunity[];
  sortable?: boolean;
  // Show the base asset (company ticker) as the row label instead of the
  // venue-specific symbol — keeps the same name consistent across venues.
  labelBase?: boolean;
  // base_asset -> best venue for that asset, for the Trade action.
  bestVenues?: Map<string, BestVenueEntry>;
}) {
  const router = useRouter();
  const [sortKey, setSortKey] = useState<SortKey | null>(null);
  const [dir, setDir] = useState<"asc" | "desc">("desc");

  const sorted = useMemo(() => {
    if (!sortable || !sortKey) return rows;
    return [...rows].sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      // Nulls always sink to the bottom regardless of direction.
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      return dir === "asc" ? av - bv : bv - av;
    });
  }, [rows, sortable, sortKey, dir]);

  function toggle(key: SortKey) {
    if (!sortable) return;
    if (sortKey === key) {
      setDir((d) => (d === "desc" ? "asc" : "desc"));
    } else {
      setSortKey(key);
      setDir("desc");
    }
  }

  function SortTh({
    k,
    label,
    className,
    title,
  }: {
    k: SortKey;
    label: string;
    className?: string;
    title?: string;
  }) {
    const active = sortKey === k;
    return (
      <th
        className={`${TH} ${className ?? ""} ${
          sortable ? "cursor-pointer select-none hover:text-ink" : ""
        } ${active ? "text-ink" : ""}`}
        title={title}
        onClick={() => toggle(k)}
        aria-sort={active ? (dir === "asc" ? "ascending" : "descending") : undefined}
      >
        <span className="inline-flex items-center gap-1">
          {label}
          {active && <span className="text-accent">{dir === "desc" ? "▼" : "▲"}</span>}
        </span>
      </th>
    );
  }

  return (
    <div className="h-full overflow-auto rounded-xl border border-edge">
      <table className="w-full border-collapse text-[13px]">
        <thead className="sticky top-0 z-10 bg-panel/95 text-left text-[11px] uppercase tracking-wide text-muted backdrop-blur">
          <tr className="shadow-[inset_0_-1px_0_theme(colors.edge)]">
            <th className={`${TH} text-right`}>#</th>
            <th className={TH}>Token</th>
            <SortTh k="price" label="Price" className="text-right" />
            <SortTh k="price_change_24h" label="24h" className="text-right" />
            <SortTh k="volume_24h" label="Volume" className="hidden text-right md:table-cell" />
            <SortTh
              k="open_interest_usd"
              label="OI"
              className="hidden text-right md:table-cell"
            />
            <SortTh
              k="annualized_funding"
              label="Funding"
              className="hidden text-right md:table-cell"
              title="Annualized funding (APR), normalized across venue funding intervals"
            />
            <SortTh
              k="interest_score"
              label="Score"
              className="cursor-help text-right text-ink"
              title={SCORE_TIP}
            />
            <th className={`${TH} text-right`}>Trade</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((o, i) => (
            <tr
              key={o.market_id}
              onClick={() =>
                router.push(`/markets/detail?id=${encodeURIComponent(o.market_id)}`)
              }
              className="cursor-pointer border-b border-edge/70 last:border-0 hover:bg-white/[0.025]"
            >
              <td className={`${TD} text-right text-xs text-muted`}>
                {sortable && sortKey ? i + 1 : o.rank}
              </td>
              <td className={TD}>
                <div className="flex items-center gap-2.5">
                  <TokenAvatar asset={o.base_asset} />
                  <div className="min-w-0 leading-tight">
                    <div className="font-medium text-ink">
                      {labelBase ? o.base_asset : o.symbol}
                    </div>
                    <div className="flex items-center gap-1 text-[11px] text-muted">
                      {o.stale && (
                        <span
                          title="Stale — source may be degraded"
                          className="inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400/80"
                        />
                      )}
                      {o.venue}
                    </div>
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
              <td className={`${TD} hidden text-right md:table-cell ${chg(o.annualized_funding)}`}>
                {fmtFundingApr(o.annualized_funding)}
              </td>
              <td
                className={`${TD} text-right text-[15px] font-semibold ${scoreColor(o.interest_score)}`}
              >
                {o.interest_score == null ? "·" : Math.round(o.interest_score)}
              </td>
              <td className={`${TD} text-right`}>
                <TradeCell row={o} best={bestVenues?.get(canonicalBaseAsset(o.symbol, o.base_asset))} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
