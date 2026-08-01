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
// Every parameter the user is approving must be an explicit, user-controlled
// value — never a hidden fabricated default. Defaults are pre-filled but editable.
const MANDATE_FIELDS = [
  ["max_total_deployed_margin", "Max total deployed margin", "1000"],
  ["max_leverage", "Max leverage", "3"],
  ["max_position_notional_per_market", "Max notional / market", "1000"],
  ["max_single_order_notional", "Max single-order notional", "500"],
  ["daily_loss_halt", "Daily-loss halt", "200"],
  ["max_drawdown", "Max drawdown", "300"],
  ["normal_slippage_bps", "Normal slippage (bps)", "10"],
  ["max_emergency_slippage_bps", "Max emergency slippage (bps)", "50"],
] as const;

export function RiskPanel({ agentId }: { agentId: number }) {
  const qc = useQueryClient();
  const risk = useEffectiveRisk(agentId);
  const authorize = useAuthorizeAdditionalRisk(agentId);
  const [fields, setFields] = useState<Record<string, string>>(
    () => Object.fromEntries(MANDATE_FIELDS.map(([k, , def]) => [k, def]))
  );
  const setField = (k: string, v: string) => setFields((f) => ({ ...f, [k]: v }));

  const createMandate = useMutation({
    mutationFn: () =>
      purp.post<{ id: number }>(`/v1/live/agents/${agentId}/mandates`, {
        body: { ...fields },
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

      <div className="mt-2 grid grid-cols-2 gap-2 md:grid-cols-4" data-testid="mandate-fields">
        {MANDATE_FIELDS.map(([k, label]) => (
          <label key={k} className="text-[11px] text-muted">
            {label}
            <input
              aria-label={label}
              data-testid={`mandate-${k}`}
              value={fields[k]}
              onChange={(e) => setField(k, e.target.value)}
              className="mt-0.5 w-full rounded border px-2 py-1 text-xs text-foreground"
            />
          </label>
        ))}
      </div>
      <div className="mt-2 flex items-center gap-2">
        <button
          type="button"
          data-testid="approve-mandate"
          onClick={() => createMandate.mutate()}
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
      <p className="mt-1 text-[11px] text-muted">
        Risk reductions apply immediately (a compliance-required reduction is flagged and refreshes exposure + incident state).
      </p>
    </section>
  );
}
