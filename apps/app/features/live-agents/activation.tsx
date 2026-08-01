"use client";
import React, { useState } from "react";
import { useActivation, useAgent, useReadiness } from "@/lib/live/hooks";
import { useLive } from "@/lib/live/provider";

const CONFIRMATIONS = [
  ["strategy_version", "I confirm the selected strategy version"],
  ["mandate", "I confirm the selected risk mandate"],
  ["effective_risk", "I confirm the effective deployed risk"],
  ["autonomous_execution", "I authorize autonomous execution"],
  ["can_lose_collateral", "I understand I can lose trading collateral"],
  ["performance_fee", "I accept the 10% performance-fee obligation"],
  ["creation_fee", "I accept the 20 USDG creation fee"],
  ["emergency_authority", "I grant emergency cancellation/closing authority"],
  ["notification_channels", "I confirm my notification channels"],
  ["eligibility_jurisdiction", "I confirm eligibility and jurisdiction"],
] as const;

/**
 * Activation is controlled by the backend readiness decision. The button is
 * disabled while readiness is BLOCKED (never enabled from local config/flags),
 * and the request submits the EXACT immutable version references + the readiness
 * snapshot version, with SEPARATE confirmations (not one generic checkbox).
 */
export function Activation({ agentId }: { agentId: number }) {
  const { environment } = useLive();
  const agent = useAgent(agentId);
  const readiness = useReadiness(agentId);
  const activate = useActivation(agentId);
  const [checks, setChecks] = useState<Record<string, boolean>>({});

  const blocked = readiness.data?.readiness_state === "BLOCKED";
  const allConfirmed = CONFIRMATIONS.every(([k]) => checks[k]);
  const canActivate = !!readiness.data && !blocked && allConfirmed && !!agent.data;

  return (
    <section data-testid="activation" aria-label="Activation">
      <p data-testid="activation-status" className="text-xs">
        {blocked
          ? `Activation blocked — ${readiness.data?.display_state}. Resolve all readiness gates.`
          : "Readiness satisfied."}
      </p>

      <fieldset className="mt-2 space-y-1">
        <legend className="text-xs font-semibold">Confirm each risk and fee separately</legend>
        {CONFIRMATIONS.map(([k, label]) => (
          <label key={k} className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              data-testid={`confirm-${k}`}
              checked={!!checks[k]}
              onChange={(e) => setChecks((c) => ({ ...c, [k]: e.target.checked }))}
            />
            {label}
          </label>
        ))}
      </fieldset>

      <button
        type="button"
        data-testid="activate-button"
        disabled={!canActivate || activate.isPending}
        onClick={() =>
          agent.data &&
          readiness.data &&
          activate.mutate({
            environment,
            strategy_version_id: agent.data.active_strategy_version_id!,
            mandate_version_id: agent.data.active_mandate_version_id!,
            effective_risk_authorization_id: 0, // resolved server-side from the agent's active authorization
            confirmations: checks,
            readiness_snapshot_version: readiness.data.snapshot_version,
          })
        }
        className="mt-2 rounded bg-green-600 px-3 py-1 text-xs font-semibold text-white disabled:opacity-50"
      >
        {activate.isPending ? "Requesting…" : "Request activation"}
      </button>
      {activate.isError && (
        <p data-testid="activation-error" className="mt-1 text-[11px] text-red-600">
          {(activate.error as any)?.code ?? "Activation rejected"}
        </p>
      )}
      <p className="mt-1 text-[11px] text-muted/70">
        Mainnet activation stays disabled while any BLOCKED_REQUIRED external gate is unresolved.
      </p>
    </section>
  );
}
