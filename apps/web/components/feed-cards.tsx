"use client";

import Link from "next/link";
import type { BestVenueEntry, Opportunity } from "@/lib/types";
import { CHANGE_WINDOW_LABEL, fmtPct, fmtPrice } from "@/lib/format";
import { canonicalBaseAsset, feedTradeTarget } from "@/lib/trade-links";
import { TokenAvatar } from "./token-avatar";
import { SCORE_TIP } from "./feed-table";

// Dexscreener-style mobile feed: one tight card per market instead of a
// horizontal-scroll table. Desktop keeps the dense table (FeedTable).

function chg(v: number | null) {
  if (v == null) return "text-muted";
  return v >= 0 ? "text-emerald-400/90" : "text-rose-400/90";
}

function Pill({ label, value }: { label: string; value: string }) {
  return (
    <span className="shrink-0 whitespace-nowrap text-[10px]">
      <span className="text-muted/70">{label} </span>
      <span className="tabular-nums text-muted">{value}</span>
    </span>
  );
}

export function FeedCards({
  rows,
  labelBase = false,
  bestVenues,
}: {
  rows: Opportunity[];
  labelBase?: boolean;
  bestVenues?: Map<string, BestVenueEntry>;
}) {
  return (
    <div className="h-full overflow-auto rounded-xl border border-edge">
      {rows.map((o) => (
        <div
          key={o.market_id}
          className="flex items-center border-b border-edge/60 last:border-b-0 active:bg-white/[0.03]"
        >
          <Link
            href={`/markets/detail?id=${encodeURIComponent(o.market_id)}`}
            className="flex min-w-0 flex-1 items-center gap-2 px-2.5 py-1.5"
          >
            <TokenAvatar asset={o.base_asset} size={28} />

          <div className="min-w-0 flex-1">
            {/* Line 1: name + opp score  ·  price */}
            <div className="flex items-baseline justify-between gap-2">
              <div className="flex min-w-0 items-baseline gap-1.5">
                <span className="truncate text-[13px] font-semibold text-ink">
                  {labelBase ? o.base_asset : o.symbol}
                </span>
                <span
                  title={SCORE_TIP}
                  className="shrink-0 text-[10px] font-semibold tabular-nums text-accent"
                >
                  {o.interest_score == null ? "·" : Math.round(o.interest_score)}
                </span>
              </div>
              <span className="shrink-0 text-[13px] font-medium tabular-nums text-ink">
                {fmtPrice(o.price)}
              </span>
            </div>

            {/* Line 2: exchange + pills  ·  24h / OI Δ */}
            <div className="mt-0.5 flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2 overflow-hidden">
                <span className="flex shrink-0 items-center gap-1 text-[11px] text-muted">
                  {o.stale && (
                    <span
                      title="Stale — source may be degraded"
                      className="inline-block h-1.5 w-1.5 rounded-full bg-amber-400/80"
                    />
                  )}
                  {o.venue}
                </span>
                {o.metric_pills.slice(0, 2).map((p) => (
                  <Pill key={p.label} label={p.label} value={p.value} />
                ))}
              </div>
              <span className="flex shrink-0 items-center gap-2 text-[11px] tabular-nums">
                <span className={chg(o.price_change_24h)}>{fmtPct(o.price_change_24h)}</span>
                {o.oi_change_pct != null ? (
                  <span className={chg(o.oi_change_pct)}>
                    OI {CHANGE_WINDOW_LABEL} {fmtPct(o.oi_change_pct, 1)}
                  </span>
                ) : null}
              </span>
            </div>
          </div>
          </Link>
          <MobileTradeLink row={o} best={bestVenues?.get(canonicalBaseAsset(o.symbol, o.base_asset))} />
        </div>
      ))}
    </div>
  );
}

// Trade-routing affordance, a sibling of the navigation Link (not nested inside
// it — interactive elements can't legally nest). Routes to the asset's best
// venue when known, else this row's venue.
function MobileTradeLink({ row, best }: { row: Opportunity; best?: BestVenueEntry }) {
  const t = feedTradeTarget(row, best);
  if (!t.url) {
    return <span className="shrink-0 px-2.5 text-[11px] text-muted/40">—</span>;
  }
  return (
    <a
      href={t.url}
      target="_blank"
      rel="noopener noreferrer"
      title={t.title}
      className="max-w-[7rem] shrink-0 truncate px-2.5 py-1.5 text-[12px] font-medium text-accent active:opacity-70"
    >
      {t.label} ↗
    </a>
  );
}
