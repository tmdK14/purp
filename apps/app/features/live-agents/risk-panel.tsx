"use client";
import React, { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "@/lib/purp";
import { useEffectiveRisk, useAuthorizeAdditionalRisk } from "@/lib/live/hooks";

/**
 * Two-step risk. THREE separate concepts are always shown: the newly approved
 * mandate ceiling, the currently effective deployed limit, and the additional
 * amount awaiting authorization. A higher approved mandate ALONE does not change
 * the effective limit — only an explicit additional-risk authorization deploys
 * it. A reduction takes effect immediately.
 */
export function RiskPanel({ agentId }: { agentId: number }) {
  const qc = useQueryClient();
  const risk = useEffectiveRisk(agentId);
  const authorize = useAuthorizeAdditionalRisk(agentId);
  const [proposed, setProposed] = useState("");

  const createMandate = useMutation({
    mutationFn: (max_total_deployed_margin: string) =>
      purp.post<{ id: number }>(`/v1/live/agents/${agentId}/mandates`, {
        body: {
          max_leverage: "3",
          max_position_notional_per_market: "1000",
          max_total_deployed_margin,
          max_single_order_notional: "500",
          daily_loss_halt: "200",
          max_drawdown: "300",
          normal_slippage_bps: "10",
          max_emergency_slippage_bps: "50",
        },
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["live", "agents", agentId, "effective-risk"] }),
  });

  const d = risk.data;
  const additional = d?.additional_awaiting_authorization ?? "0";
  const hasPending = additional !== "0" && additional !== "0.000000000000000000";

  return (
    <section data-testid="risk-panel" aria-label="Risk">
      <div className="grid grid-cols-3 gap-2 text-xs">
        <div>
          <div className="text-muted">Newly approved ceiling</div>
          <div data-testid="approved-limit">{d?.approved_limit ?? "—"}</div>
        </div>
        <div>
          <div className="text-muted">Currently effective (deployed)</div>
          <div data-testid="effective-limit">{d?.effective_limit ?? "—"}</div>
        </div>
        <div>
          <div className="text-muted">Additional awaiting authorization</div>
          <div data-testid="additional-awaiting">{additional}</div>
        </div>
      </div>

      {hasPending && (
        <p data-testid="not-deployed-note" className="mt-1 text-[11px] text-amber-700">
          A higher approved mandate does not increase effective risk until you authorize deployment.
        </p>
      )}

      <div className="mt-2 flex items-center gap-2">
        <input
          aria-label="Proposed ceiling"
          value={proposed}
          onChange={(e) => setProposed(e.target.value)}
          className="w-32 rounded border px-2 py-1 text-xs"
        />
        <button
          type="button"
          data-testid="approve-mandate"
          onClick={() => createMandate.mutate(proposed)}
          className="rounded border px-2 py-1 text-xs"
        >
          Step 1 · Approve mandate
        </button>
        <button
          type="button"
          data-testid="authorize-deploy"
          disabled={!d}
          onClick={() =>
            d &&
            authorize.mutate({
              mandate_version_id: d.mandate_version_id,
              additional_deployed_margin: additional,
            })
          }
          className="rounded bg-black px-2 py-1 text-xs text-white disabled:opacity-50"
        >
          Step 2 · Authorize deployment
        </button>
      </div>
      <p className="mt-1 text-[11px] text-muted/70">
        Risk reductions apply immediately (a compliance-required reduction is flagged and refreshes exposure + incident state).
      </p>
    </section>
  );
}
