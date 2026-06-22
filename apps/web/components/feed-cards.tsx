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
    <span className="shrink-0 whitespace-nowrap text-[10px]">
      <span className="text-muted/70">{label} </span>
      <span className="tabular-nums text-muted">{value}</span>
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
          className={`flex items-center gap-2 border-b border-l-2 border-edge/60 px-2.5 py-1.5 last:border-b-0 active:bg-white/[0.03] ${
            RISK_BAR[o.risk_level] ?? RISK_BAR.Unknown
          }`}
        >
          <TokenAvatar asset={o.base_asset} size={28} />

          <div className="min-w-0 flex-1">
            {/* Line 1: name + opp score  ·  price */}
            <div className="flex items-baseline justify-between gap-2">
              <div className="flex min-w-0 items-baseline gap-1.5">
                <span className="truncate text-[13px] font-semibold text-ink">{o.symbol}</span>
                <span className="shrink-0 text-[10px] font-semibold tabular-nums text-accent">
                  {o.interest_score == null ? "—" : Math.round(o.interest_score)}
                </span>
              </div>
              <span className="shrink-0 text-[13px] font-medium tabular-nums text-ink">
                {fmtPrice(o.price)}
              </span>
            </div>

            {/* Line 2: exchange + pills  ·  24h / OI Δ */}
            <div className="mt-0.5 flex items-center justify-between gap-2">
              <div className="flex min-w-0 items-center gap-2 overflow-hidden">
                <span className="shrink-0 text-[11px] text-muted">{o.venue}</span>
                {o.metric_pills.slice(0, 2).map((p) => (
                  <Pill key={p.label} label={p.label} value={p.value} />
                ))}
              </div>
              <span className="flex shrink-0 items-center gap-2 text-[11px] tabular-nums">
                <span className={chg(o.price_change_24h)}>{fmtPct(o.price_change_24h)}</span>
                {o.oi_change_pct != null ? (
                  <span className={chg(o.oi_change_pct)}>
                    OI {fmtPct(o.oi_change_pct, 1)}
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
