"use client";

import type { ExecutionPreview } from "@/lib/types";
import { scoreColor } from "./score-badge";

// Read on the venue before the clip goes out: depth, funding, spread, crowding,
// plus any flags. Reference panel, not an order ticket (that sits above it).
function Line({ label, value }: { label: string; value: string }) {
  return (
    <div className="py-1.5">
      <div className="font-mono text-[10px] uppercase tracking-wider text-muted/70">{label}</div>
      <div className="mt-0.5 text-[12px] leading-snug text-ink/85">{value}</div>
    </div>
  );
}

export function ExecutionPreviewPanel({ preview }: { preview: ExecutionPreview | null }) {
  if (!preview) return null;

  return (
    <section className="rounded-xl border border-edge bg-card p-3.5">
      <div className="flex items-center justify-between">
        <h2 className="font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
          Conditions
        </h2>
        <span className="flex items-baseline gap-1">
          <span className="font-mono text-[9px] uppercase tracking-wider text-muted/70">Exec</span>
          <span className={`font-mono text-[14px] font-bold tabular-nums ${scoreColor(preview.execution_score)}`}>
            {preview.execution_score == null ? "·" : Math.round(preview.execution_score)}
          </span>
        </span>
      </div>

      {preview.low_confidence ? (
        <div className="mt-2 rounded-md border-l-2 border-muted/40 bg-panel/60 px-2.5 py-1.5 text-[11px] leading-snug text-muted">
          {preview.confidence_note || "Verify before routing."}
        </div>
      ) : null}

      <div className="mt-2 divide-y divide-edge/60">
        <Line label="Depth / slippage" value={preview.estimated_slippage_note} />
        <Line label="Funding" value={preview.funding_note} />
        <Line label="Spread" value={preview.liquidity_note} />
        <Line label="Crowding" value={preview.crowding_note} />
      </div>

      {preview.warnings.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {preview.warnings.map((w) => (
            <span
              key={w}
              className="rounded border border-edge bg-panel/60 px-1.5 py-0.5 font-mono text-[10px] text-muted"
            >
              {w}
            </span>
          ))}
        </div>
      )}
    </section>
  );
}
