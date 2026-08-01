"use client";
import React from "react";
import { useLive } from "@/lib/live/provider";
import { useEligibility } from "@/lib/live/hooks";

const ACTION: Record<string, string> = {
  APPROVED: "Eligible.",
  REJECTED: "Not eligible. Contact support if you believe this is an error.",
  EXPIRED: "Eligibility expired — refresh required.",
  UNKNOWN: "Eligibility not established — complete verification.",
  MANUAL_REVIEW: "Under manual review.",
  PROVIDER_UNAVAILABLE: "Screening provider unavailable — try again later.",
};

/**
 * Eligibility shows ONLY the decision state and a generic permitted action. It
 * never exposes detailed wallet-risk or sanctions evidence that could facilitate
 * screening evasion. Fails closed (anything other than current APPROVED blocks).
 */
export function Eligibility() {
  const { environment } = useLive();
  const { data, isLoading } = useEligibility(environment);
  if (isLoading || !data) return <div data-testid="eligibility-loading">Loading eligibility…</div>;
  return (
    <section data-testid="eligibility" aria-label="Eligibility">
      <div data-testid="eligibility-state" className="text-xs font-semibold">{data.state}</div>
      <p className="text-[11px] text-muted">{ACTION[data.state] ?? "Not eligible."}</p>
      {data.expires_at && <p className="text-[11px] text-muted/70">Expires: {new Date(data.expires_at).toISOString().slice(0, 10)}</p>}
      {/* Deliberately NO detailed screening/sanctions evidence is rendered. */}
    </section>
  );
}
