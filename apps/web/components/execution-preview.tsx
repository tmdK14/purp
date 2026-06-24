"use client";

import type { ExecutionPreview } from "@/lib/types";
import { scoreColor } from "./score-badge";
import { TradeButton } from "./trade-button";

// Pre-trade intelligence panel — NOT an order ticket. Tells the trader what to
// check (slippage / funding / liquidity / crowding) and surfaces honest
// warnings before they route out to the venue.
function Note({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wide text-muted/70">{label}</div>
      <div className="mt-0.5 text-[13px] leading-relaxed text-ink/85">{value}</div>
    </div>
  );
}

export function ExecutionPreviewPanel({ preview }: { preview: ExecutionPreview | null }) {
  if (!preview) return null;

  return (
    <section className="rounded-2xl border border-edge bg-card p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">
          Execution preview
        </h2>
        <div className="flex items-center gap-3 text-[11px] text-muted">
          <span>
            Exec Score{" "}
            <span className={`font-semibold tabular-nums ${scoreColor(preview.execution_score)}`}>
              {preview.execution_score == null ? "·" : Math.round(preview.execution_score)}
            </span>
          </span>
          <span>Risk {preview.risk_level}</span>
        </div>
      </div>

      {preview.low_confidence ? (
        <div className="mt-3 flex items-center gap-1.5 rounded-md bg-amber-500/10 px-2.5 py-1.5 text-[12px] text-amber-300/90">
          <span aria-hidden>⚠</span>
          {preview.confidence_note || "Verify before routing."}
        </div>
      ) : null}

      <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Note label="Estimated slippage" value={preview.estimated_slippage_note} />
        <Note label="Funding condition" value={preview.funding_note} />
        <Note label="Liquidity condition" value={preview.liquidity_note} />
        <Note label="Crowding" value={preview.crowding_note} />
      </div>

      {preview.warnings.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-x-2 gap-y-1.5">
          <span className="text-[11px] uppercase tracking-wide text-amber-400/70">Warnings</span>
          {preview.warnings.map((w) => (
            <span
              key={w}
              className="rounded-md bg-amber-500/10 px-2 py-0.5 text-[12px] text-amber-300/90"
            >
              {w}
            </span>
          ))}
        </div>
      )}

      <div className="mt-4 flex items-center gap-2">
        <TradeButton
          venue={preview.venue}
          tradeUrl={preview.trade_url}
          isDeepLink={preview.is_deep_link}
          stale={preview.stale}
        />
        <span className="text-[11px] text-muted">
          Purp routes you to the venue. It does not place orders or hold funds.
        </span>
      </div>
    </section>
  );
}
