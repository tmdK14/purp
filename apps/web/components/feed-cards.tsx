"use client";

import Link from "next/link";
import type { Opportunity } from "@/lib/types";
import { CHANGE_WINDOW_LABEL, fmtPct, fmtPrice } from "@/lib/format";
import { TokenAvatar } from "./token-avatar";
import { SCORE_TIP } from "./feed-table";
import { MoverLabels } from "./mover-label";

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
}: {
  rows: Opportunity[];
  labelBase?: boolean;
}) {
  return (
    <div className="h-full overflow-auto rounded-xl border border-edge">
      {rows.map((o) => (
        <Link
          key={o.market_id}
          href={`/markets/detail?id=${encodeURIComponent(o.market_id)}`}
          className="flex items-center gap-2 border-b border-edge/60 px-2.5 py-1.5 last:border-b-0 active:bg-white/[0.03]"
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
                      title="Stale. Source may be degraded."
                      className="inline-block h-1.5 w-1.5 rounded-full bg-muted/70"
                    />
                  )}
                  {o.venue}
                </span>
                {o.mover_labels?.length ? (
                  <MoverLabels labels={o.mover_labels} max={1} />
                ) : (
                  o.metric_pills.slice(0, 2).map((p) => (
                    <Pill key={p.label} label={p.label} value={p.value} />
                  ))
                )}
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
      ))}
    </div>
  );
}
