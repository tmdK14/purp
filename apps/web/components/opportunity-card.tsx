import Link from "next/link";
import type { Opportunity } from "@/lib/types";
import { fmtPrice } from "@/lib/format";
import { scoreColor } from "./score-badge";
import { StatusTags } from "./status-tags";

const RISK_COLOR: Record<string, string> = {
  Low: "text-emerald-400",
  Medium: "text-amber-400",
  High: "text-rose-400",
  Unknown: "text-muted",
};

function Score({ label, value }: { label: string; value: number | null }) {
  return (
    <div className="text-right">
      <div className="text-[10px] uppercase tracking-wide text-muted">{label}</div>
      <div className={`text-xl font-bold tabular-nums ${scoreColor(value)}`}>
        {value == null ? "—" : Math.round(value)}
      </div>
    </div>
  );
}

export function OpportunityCard({ o }: { o: Opportunity }) {
  return (
    <Link
      href={`/markets/detail?id=${encodeURIComponent(o.market_id)}`}
      className="block rounded-xl border border-edge bg-card p-4 transition-colors hover:border-accent/50"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold tabular-nums text-muted">#{o.rank}</span>
            <span className="truncate text-base font-semibold text-ink">{o.symbol}</span>
          </div>
          <div className="mt-0.5 text-xs text-muted">
            {o.venue} · {fmtPrice(o.price)}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-4">
          <Score label="Opp" value={o.interest_score} />
          <Score label="Quality" value={o.quality_score} />
        </div>
      </div>

      <p className="mt-3 text-sm leading-relaxed text-ink/90">{o.main_reason}</p>

      {o.metric_pills.length ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {o.metric_pills.map((p) => (
            <span key={p.label} className="rounded-md bg-panel px-2 py-1 text-xs">
              <span className="text-muted">{p.label} </span>
              <span className="font-medium tabular-nums text-ink">{p.value}</span>
            </span>
          ))}
        </div>
      ) : null}

      <div className="mt-3 flex items-start gap-2 text-xs">
        <span
          className={`shrink-0 font-semibold uppercase ${RISK_COLOR[o.risk_level] ?? "text-muted"}`}
        >
          {o.risk_level} risk
        </span>
        <span className="text-muted">{o.risk_summary}</span>
      </div>

      <div className="mt-3 flex items-center justify-between gap-2">
        <StatusTags tags={o.tags} max={3} />
        <span className="shrink-0 text-xs font-medium text-accent">View Breakdown →</span>
      </div>
    </Link>
  );
}
