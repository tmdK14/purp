"use client";
import React from "react";
import { useCreationFee } from "@/lib/live/hooks";

/**
 * The 20 USDG creation fee, shown SEPARATELY from trading collateral. Distinct
 * states: payment pending / confirmed / provisioning / refund owed / refund
 * completed. REFUND_OWED is never labeled "Refunded". Fee settlement never
 * implies the agent is live-ready (live_ready is always false).
 */
export function CreationFee({ agentId }: { agentId: number }) {
  const { data, isLoading } = useCreationFee(agentId);
  if (isLoading) return <div data-testid="fee-loading">Loading creation fee…</div>;
  if (!data) return <div data-testid="fee-none">No creation fee.</div>;

  const usdg = (data.amount_base_units / 1_000_000).toString();
  const step = data.latest_step;
  const label = data.refund_owed
    ? "Refund owed"
    : data.refunded
      ? "Refund completed"
      : step === "SETTLEMENT_VERIFIED" || step === "FEE_FINALIZED"
        ? "Payment confirmed"
        : step === "USER_AUTHORIZED"
          ? "Payment submitted"
          : step === "RESOURCES_PROVISIONED"
            ? "Provisioning"
            : "Payment pending";

  return (
    <section data-testid="creation-fee" aria-label="Creation fee (separate from collateral)">
      <div className="text-xs">
        <div className="font-semibold">Agent creation fee — {usdg} USDG</div>
        <div className="text-muted">Charged separately from trading collateral.</div>
        <div data-testid="fee-state" className="mt-1">
          {label}
        </div>
        {data.refund_owed && (
          <p data-testid="refund-owed" className="text-amber-700">
            Refund owed — an obligation, not yet a completed refund.
          </p>
        )}
        {/* Never imply live-ready from fee settlement. */}
        <p data-testid="not-live-ready" className="mt-1 text-[11px] text-muted/70">
          Paying the creation fee does not make the agent live-ready.
        </p>
      </div>
    </section>
  );
}
