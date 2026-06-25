"use client";

import type { VenueExecutionOption } from "@/lib/types";
import { fmtFundingApr, fmtNum, fmtUsd } from "@/lib/format";
import { scoreColor } from "./score-badge";
import { TradeButton } from "./trade-button";

// Same asset across venues, ranked by Execution Score. Desktop = dense table;
// mobile = cards (never a wide horizontal-scroll table on a phone).

function ExecScore({ v }: { v: number | null }) {
  return (
    <span className={`font-mono font-semibold tabular-nums ${scoreColor(v)}`}>
      {v == null ? "·" : Math.round(v)}
    </span>
  );
}

// Muted marker shown next to a low-confidence execution score (thin/stale/single
// venue), so the number is never read as authoritative on its own.
function ConfidenceFlag({ low, note }: { low: boolean; note: string }) {
  if (!low) return null;
  return (
    <span
      title={note || "Verify before routing."}
      className="ml-1 inline-block h-1.5 w-1.5 rounded-full bg-muted/70 align-middle"
    />
  );
}

const RISK_TONE: Record<string, string> = {
  Low: "text-emerald-400/90",
  Medium: "text-muted",
  High: "text-rose-400/90",
  Unknown: "text-muted",
};

export function VenueComparisonTable({
  venues,
  bestMarketId,
}: {
  venues: VenueExecutionOption[];
  bestMarketId: string | null;
}) {
  // A single venue is not a comparison — say so honestly rather than render a
  // one-row "ranking" (the best-venue panel above still gives a trade path).
  if (venues.length < 2) {
    return (
      <section>
        <h2 className="mb-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
          Cross-venue routing
        </h2>
        <div className="rounded-xl border border-edge bg-card p-6 text-center text-sm text-muted">
          Only one live venue for this asset. Nothing to compare yet.
        </div>
      </section>
    );
  }

  return (
    <section>
      <h2 className="mb-2 font-mono text-[11px] font-semibold uppercase tracking-wider text-muted">
        Cross-venue routing
      </h2>

      {/* Desktop table */}
      <div className="hidden overflow-hidden rounded-xl border border-edge sm:block">
        <table className="w-full text-[13px]">
          <thead className="bg-card text-left text-[11px] uppercase tracking-wide text-muted">
            <tr>
              {["Venue", "Exec", "Spread", "Funding", "OI", "Volume", "Risk", "Trade"].map((c) => (
                <th key={c} className="whitespace-nowrap px-3 py-2 font-medium">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {venues.map((v) => (
              <tr
                key={v.market_id}
                className={`border-t border-edge/70 ${v.market_id === bestMarketId ? "bg-accent/[0.06]" : ""}`}
              >
                <td className="whitespace-nowrap px-3 py-2.5">
                  <span className="flex items-center gap-1.5 font-medium text-ink">
                    {v.stale && (
                      <span
                        title="Stale. Source may be degraded."
                        className="inline-block h-1.5 w-1.5 rounded-full bg-muted/70"
                      />
                    )}
                    {v.venue}
                    {v.market_id === bestMarketId && (
                      <span className="rounded-full bg-accent/15 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-accent">
                        Best
                      </span>
                    )}
                  </span>
                </td>
                <td className="px-3 py-2.5 font-mono tabular-nums">
                  <ExecScore v={v.execution_score} />
                  <ConfidenceFlag low={v.low_confidence} note={v.confidence_note} />
                </td>
                <td className="px-3 py-2.5 font-mono tabular-nums text-muted">{fmtNum(v.spread_bps, 2)}</td>
                <td className="px-3 py-2.5 font-mono tabular-nums text-muted">{fmtFundingApr(v.annualized_funding)}</td>
                <td className="px-3 py-2.5 font-mono tabular-nums text-muted">{fmtUsd(v.open_interest_usd)}</td>
                <td className="px-3 py-2.5 font-mono tabular-nums text-muted">{fmtUsd(v.volume_24h)}</td>
                <td className={`px-3 py-2.5 ${RISK_TONE[v.risk_level] ?? "text-muted"}`}>{v.risk_level}</td>
                <td className="px-3 py-2.5">
                  <TradeButton
                    venue={v.venue}
                    tradeUrl={v.trade_url}
                    isDeepLink={v.is_deep_link}
                    stale={v.stale}
                    variant="secondary"
                    className="px-3 py-1 text-xs"
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Mobile cards */}
      <div className="space-y-2 sm:hidden">
        {venues.map((v) => (
          <div
            key={v.market_id}
            className={`rounded-xl border p-3 ${v.market_id === bestMarketId ? "border-accent/30 bg-accent/[0.05]" : "border-edge bg-card"}`}
          >
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 font-medium text-ink">
                {v.stale && <span className="inline-block h-1.5 w-1.5 rounded-full bg-muted/70" />}
                {v.venue}
                {v.market_id === bestMarketId && (
                  <span className="rounded-full bg-accent/15 px-1.5 py-0.5 text-[9px] font-semibold uppercase text-accent">
                    Best
                  </span>
                )}
              </span>
              <span className="text-[11px] text-muted">
                Exec <ExecScore v={v.execution_score} />
                <ConfidenceFlag low={v.low_confidence} note={v.confidence_note} />
              </span>
            </div>
            <div className="mt-2 grid grid-cols-2 gap-y-1 font-mono text-[12px] tabular-nums text-muted">
              <span>Spread {fmtNum(v.spread_bps, 2)}</span>
              <span>Funding {fmtFundingApr(v.annualized_funding)}</span>
              <span>OI {fmtUsd(v.open_interest_usd)}</span>
              <span>Vol {fmtUsd(v.volume_24h)}</span>
              <span className={RISK_TONE[v.risk_level] ?? "text-muted"}>Risk {v.risk_level}</span>
            </div>
            <div className="mt-3">
              <TradeButton
                venue={v.venue}
                tradeUrl={v.trade_url}
                isDeepLink={v.is_deep_link}
                stale={v.stale}
                variant="secondary"
                className="w-full"
              />
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
