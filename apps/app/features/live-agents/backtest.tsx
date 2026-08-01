"use client";
import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "@/lib/purp";
import type { Schemas } from "@/lib/purp";
import { useBacktests } from "@/lib/live/hooks";

type Backtest = Schemas["LiveBacktestOut"];

/** Mandatory, always-visible historical-backtest disclosure. Backtests are a
 * SEPARATE historical research feature — never expected/predicted performance and
 * never combined with live-agent dashboard metrics. */
function HistoricalLabels() {
  return (
    <ul data-testid="backtest-labels" className="text-[11px] text-muted/80">
      <li>Historical data only.</li>
      <li>Not live execution.</li>
      <li>Not predictive.</li>
      <li>Not a promise or guarantee of future results.</li>
      <li>Fees, liquidity, slippage, and market conditions may differ.</li>
    </ul>
  );
}

export function Backtest({ agentId }: { agentId: number }) {
  const qc = useQueryClient();
  const list = useBacktests(agentId);
  const [market, setMarket] = useState("BTC");

  const create = useMutation({
    mutationFn: () =>
      purp.post<Backtest>(`/v1/live/agents/${agentId}/backtests`, {
        body: {
          strategy_version_id: 1,
          market,
          start: "2026-01-01T00:00:00Z",
          end: "2026-02-01T00:00:00Z",
        },
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["live", "agents", agentId, "backtests"] }),
  });

  return (
    <section data-testid="backtest" aria-label="Historical backtest (research)">
      <h3 className="text-sm font-semibold">Historical backtest</h3>
      <HistoricalLabels />
      <div className="mt-2 flex gap-2">
        <input aria-label="Market" value={market} onChange={(e) => setMarket(e.target.value)} className="w-24 rounded border px-2 py-1 text-xs" />
        <button type="button" data-testid="run-backtest" disabled={create.isPending} onClick={() => create.mutate()} className="rounded border px-2 py-1 text-xs">
          {create.isPending ? "Running…" : "Run historical backtest"}
        </button>
      </div>
      <ul className="mt-2 space-y-1">
        {(list.data ?? []).map((b) => (
          <li key={b.id} data-testid="backtest-result" className="rounded border p-2 text-xs">
            <div>Backtest #{b.id} · {b.status}</div>
            {/* Truthful flags from the backend; never presented as expected performance. */}
            <div data-testid="historical-flag" className="text-[11px] text-muted">
              Historical · not live · not a prediction · not a guarantee
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}
