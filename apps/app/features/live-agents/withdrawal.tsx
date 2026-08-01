"use client";
import React from "react";
import { useWithdrawalReadiness } from "@/lib/live/hooks";

/**
 * Withdrawal readiness renders every blocking condition as an individually
 * visible typed reason (code, current value, required value, manual-review flag).
 * The withdrawal itself is user-authorized/signed to the account's own L1 address;
 * the trading signer never signs a withdrawal.
 */
export function Withdrawal({ agentId }: { agentId: number }) {
  const { data, isLoading } = useWithdrawalReadiness(agentId);
  if (isLoading || !data) return <div data-testid="withdrawal-loading">Loading withdrawal readiness…</div>;
  return (
    <section data-testid="withdrawal" aria-label="Withdrawal readiness">
      <div data-testid="withdrawal-overall" className="text-xs font-semibold">
        {data.ready ? "Ready to prepare withdrawal" : data.requires_manual_review ? "Manual review required" : "Not ready"}
      </div>
      <ul className="mt-2 space-y-0.5">
        {data.conditions.map((c) => (
          <li key={c.condition_code} data-testid="withdrawal-condition" data-ok={c.ok ? "true" : "false"} className="grid grid-cols-4 gap-2 text-xs">
            <span>{c.condition_code}</span>
            <span>{c.ok ? "ok" : "blocked"}</span>
            <span title="current">{c.current_value}</span>
            <span title="required">{c.required_value}{c.manual_review ? " · manual review" : ""}</span>
          </li>
        ))}
      </ul>
      <p className="mt-1 text-[11px] text-muted/70">Withdrawals are user-signed to your own L1 address; the trading signer never signs one.</p>
    </section>
  );
}
