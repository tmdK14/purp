"use client";

import type { VenueComparison } from "@/lib/types";
import { scoreColor } from "./score-badge";
import { TradeButton } from "./trade-button";

// Where the clip should go: the single cleanest book, with a direct route to it.
// Top of the trade rail on the detail page.
export function BestVenuePanel({
  comparison,
  baseAsset,
}: {
  comparison: VenueComparison | null;
  baseAsset: string;
}) {
  if (!comparison || !comparison.best_market_id || comparison.venues.length === 0) {
    return null;
  }
  const best =
    comparison.venues.find((v) => v.market_id === comparison.best_market_id) ?? comparison.venues[0];

  return (
    <section className="overflow-hidden rounded-xl border border-accent/25 bg-accent/[0.04] p-3.5">
      <div className="flex items-center justify-between">
        <span className="font-mono text-[10px] uppercase tracking-wider text-accent/80">
          Best book · {baseAsset}
        </span>
        <span className="flex items-baseline gap-1">
          <span className="font-mono text-[9px] uppercase tracking-wider text-muted/70">Exec</span>
          <span className={`font-mono text-[15px] font-bold tabular-nums ${scoreColor(best.execution_score)}`}>
            {best.execution_score == null ? "·" : Math.round(best.execution_score)}
          </span>
        </span>
      </div>

      <div className="mt-1.5 text-lg font-bold leading-none text-ink">{best.venue}</div>
      <p className="mt-1.5 text-[12px] leading-relaxed text-ink/75">{best.reason}</p>

      {best.low_confidence ? (
        <p className="mt-2 rounded-md border-l-2 border-muted/40 bg-panel/60 px-2 py-1 text-[11px] leading-snug text-muted">
          {best.confidence_note || "Verify before routing."}
        </p>
      ) : null}

      <div className="mt-3">
        <TradeButton
          venue={best.venue}
          tradeUrl={best.trade_url}
          isDeepLink={best.is_deep_link}
          stale={best.stale}
          className="w-full"
        />
      </div>
    </section>
  );
}
