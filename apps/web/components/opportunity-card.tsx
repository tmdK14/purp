import Link from "next/link";
import type { Opportunity } from "@/lib/types";
import { fmtPrice } from "@/lib/format";
import { scoreColor } from "./score-badge";

const RISK_CHIP: Record<string, string> = {
  Low: "text-emerald-400 bg-emerald-500/10",
  Medium: "text-amber-400 bg-amber-500/10",
  High: "text-rose-400 bg-rose-500/10",
  Unknown: "text-muted bg-white/5",
};

export function OpportunityCard({ o }: { o: Opportunity }) {
  return (
    <Link
      href={`/markets/detail?id=${encodeURIComponent(o.market_id)}`}
      className="block rounded-lg border border-edge bg-card px-4 py-3 transition-colors hover:border-accent/40"
    >
      {/* Line 1 — what + how hot */}
      <div className="flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-baseline gap-2">
          <span className="text-xs tabular-nums text-muted">#{o.rank}</span>
          <span className="truncate text-sm font-semibold text-ink">{o.symbol}</span>
          <span className="truncate text-xs text-muted">{o.venue}</span>
        </div>
        <div className="flex shrink-0 items-baseline gap-1">
          <span
            className={`text-lg font-semibold leading-none tabular-nums ${scoreColor(o.interest_score)}`}
          >
            {o.interest_score == null ? "—" : Math.round(o.interest_score)}
          </span>
          <span className="text-[10px] uppercase text-muted">opp</span>
        </div>
      </div>

      {/* Line 2 — price + quality + risk */}
      <div className="mt-1.5 flex items-center justify-between gap-2 text-xs">
        <span className="tabular-nums text-muted">{fmtPrice(o.price)}</span>
        <div className="flex items-center gap-2">
          <span className="text-muted">
            Q{" "}
            <span className={`tabular-nums ${scoreColor(o.quality_score)}`}>
              {o.quality_score == null ? "—" : Math.round(o.quality_score)}
            </span>
          </span>
          <span
            className={`rounded px-1.5 py-0.5 text-[10px] font-medium uppercase ${
              RISK_CHIP[o.risk_level] ?? RISK_CHIP.Unknown
            }`}
          >
            {o.risk_level}
          </span>
        </div>
      </div>

      {/* Line 3 — key metrics only */}
      {o.metric_pills.length ? (
        <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
          {o.metric_pills.map((p) => (
            <span key={p.label}>
              <span className="text-muted">{p.label} </span>
              <span className="tabular-nums text-ink">{p.value}</span>
            </span>
          ))}
        </div>
      ) : null}
    </Link>
  );
}
