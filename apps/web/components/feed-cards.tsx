"use client";

import Link from "next/link";
import type { Opportunity } from "@/lib/types";
import { fmtPct, fmtPrice } from "@/lib/format";
import { TokenAvatar } from "./token-avatar";

// Dexscreener-style mobile feed: one rich card per market instead of a
// horizontal-scroll table. Desktop keeps the dense table (FeedTable).

const RISK_BAR: Record<string, string> = {
  Low: "border-l-emerald-400/70",
  Medium: "border-l-amber-400/70",
  High: "border-l-rose-400/70",
  Unknown: "border-l-edge",
};

function chg(v: number | null) {
  if (v == null) return "text-muted";
  return v >= 0 ? "text-emerald-400/90" : "text-rose-400/90";
}

function Pill({ label, value }: { label: string; value: string }) {
  return (
    <span className="rounded-md bg-white/[0.04] px-1.5 py-0.5 text-[10px]">
      <span className="text-muted">{label} </span>
      <span className="tabular-nums text-ink/90">{value}</span>
    </span>
  );
}

export function FeedCards({ rows }: { rows: Opportunity[] }) {
  return (
    <div className="h-full overflow-auto rounded-xl border border-edge">
      {rows.map((o) => (
        <Link
          key={o.market_id}
          href={`/markets/detail?id=${encodeURIComponent(o.market_id)}`}
          className={`flex gap-2.5 border-b border-l-2 border-edge/70 px-3 py-2.5 last:border-b-0 active:bg-white/[0.03] ${
            RISK_BAR[o.risk_level] ?? RISK_BAR.Unknown
          }`}
        >
          <div className="pt-0.5">
            <TokenAvatar asset={o.base_asset} size={34} />
          </div>

          <div className="min-w-0 flex-1">
            {/* Top line: name + opp score  ·  price */}
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <span className="truncate font-semibold text-ink">{o.symbol}</span>
                <span className="shrink-0 rounded bg-accent/15 px-1 py-px text-[10px] font-semibold tabular-nums text-accent">
                  {o.interest_score == null ? "—" : Math.round(o.interest_score)}
                </span>
              </div>
              <span className="shrink-0 font-semibold tabular-nums text-ink">
                {fmtPrice(o.price)}
              </span>
            </div>

            {/* Second line: exchange  ·  24h + OI Δ */}
            <div className="mt-0.5 flex items-center justify-between gap-2">
              <span className="truncate text-[11px] text-muted">{o.venue}</span>
              <span className="flex shrink-0 items-center gap-2 text-[11px] tabular-nums">
                <span className={chg(o.price_change_24h)}>24H {fmtPct(o.price_change_24h)}</span>
                {o.oi_change_pct != null ? (
                  <span className={chg(o.oi_change_pct)}>
                    OI {fmtPct(o.oi_change_pct, 1)}
                  </span>
                ) : null}
              </span>
            </div>

            {/* Metric pills (Vol / OI / Funding / Spread from the backend) */}
            {o.metric_pills.length ? (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {o.metric_pills.map((p) => (
                  <Pill key={p.label} label={p.label} value={p.value} />
                ))}
              </div>
            ) : null}
          </div>
        </Link>
      ))}
    </div>
  );
}
