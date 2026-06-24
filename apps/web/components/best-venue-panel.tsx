"use client";

import type { VenueComparison } from "@/lib/types";
import { scoreColor } from "./score-badge";
import { TradeButton } from "./trade-button";

// "Where should I trade it?" — the single best venue, with the cleanest path to
// act. Sits above the charts on the detail page.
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
  const best = comparison.venues.find((v) => v.market_id === comparison.best_market_id) ?? comparison.venues[0];

  return (
    <section className="overflow-hidden rounded-2xl border border-accent/25 bg-accent/[0.04]">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-4 px-4 py-4 sm:px-5">
        <div className="min-w-0 flex-1">
          <div className="text-[11px] uppercase tracking-wide text-muted">
            Best venue to trade {baseAsset} right now
          </div>
          <div className="mt-1 flex items-baseline gap-2">
            <span className="text-xl font-bold text-ink">{best.venue}</span>
            <span className="text-[11px] text-muted">Execution Score</span>
            <span className={`text-xl font-bold tabular-nums ${scoreColor(best.execution_score)}`}>
              {best.execution_score == null ? "·" : Math.round(best.execution_score)}
            </span>
          </div>
          <p className="mt-1.5 max-w-2xl text-[13px] leading-relaxed text-ink/80">
            {best.reason}
          </p>
          {best.low_confidence ? (
            <p className="mt-2 inline-flex items-center gap-1.5 rounded-md bg-amber-500/10 px-2 py-1 text-[12px] text-amber-300/90">
              <span aria-hidden>⚠</span>
              {best.confidence_note || "Verify before routing."}
            </p>
          ) : null}
        </div>
        <TradeButton
          venue={best.venue}
          tradeUrl={best.trade_url}
          isDeepLink={best.is_deep_link}
          stale={best.stale}
        />
      </div>
    </section>
  );
}
