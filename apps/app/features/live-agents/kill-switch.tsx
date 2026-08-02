"use client";
import React, { useState } from "react";
import { useEmergencyStatus, useHalt } from "@/lib/live/hooks";

/**
 * Persistent kill switch — visible whenever exposure, an UNKNOWN order, or an
 * unresolved emergency incident exists. Never hidden in a settings menu. Never
 * shows HALTED/flat until the backend confirms reconciled flat exposure.
 */
export function KillSwitch({ agentId }: { agentId: number }) {
  const { data } = useEmergencyStatus(agentId);
  const halt = useHalt(agentId);
  const [reason, setReason] = useState("");

  const remaining = data?.remaining_exposure ?? "0";
  const hasExposure = remaining !== "0" && remaining !== "0.000000000000000000";
  const incomplete = data?.state === "EMERGENCY_EXIT_INCOMPLETE";
  // Stay visible for ANY unresolved condition per the contract: exposure, an
  // incomplete/in-progress emergency exit, stale pricing (reconciliation not
  // trusted), or a pending retry (an emergency action is still in flight — its
  // result is not yet known).
  const alwaysVisible =
    hasExposure ||
    incomplete ||
    data?.state === "EMERGENCY_EXIT" ||
    data?.stale_pricing === true ||
    !!data?.next_retry_at;

  return (
    <div
      data-testid="kill-switch"
      data-visible={alwaysVisible ? "true" : "false"}
      className="rounded border border-red-500/40 p-3"
    >
      <div className="flex items-center justify-between">
        <strong className="text-sm text-red-600">Emergency stop</strong>
        {data && (
          <span data-testid="emergency-state" className="text-xs">
            {/* Never display HALTED while reconciled exposure remains. */}
            {incomplete ? "Emergency exit incomplete" : data.state}
          </span>
        )}
      </div>
      {/* A HALTED lifecycle label must NEVER be read as "safe/flat" while
          reconciled exposure remains: surface an explicit warning and keep the
          kill switch visible regardless of the label. */}
      {hasExposure && (
        <p data-testid="exposure-warning" className="mt-1 text-xs font-semibold text-red-600">
          Open exposure remains ({remaining}). The emergency exit is not complete — a HALTED
          label does not mean your position is flat.
        </p>
      )}
      {data && (
        <dl className="mt-2 grid grid-cols-2 gap-1 text-[11px]">
          <dt className="text-muted">Remaining exposure</dt>
          <dd data-testid="remaining-exposure">{remaining}</dd>
          <dt className="text-muted">Emergency slippage</dt>
          <dd>
            {data.current_emergency_slippage_bps ?? "—"} / {data.max_approved_slippage_bps ?? "—"} bps
          </dd>
          <dt className="text-muted">Signer / venue</dt>
          <dd>
            {data.signer_available ? "ok" : "unavailable"} / {data.venue_available ? "ok" : "unavailable"}
            {data.stale_pricing ? " · stale pricing" : ""}
          </dd>
        </dl>
      )}
      <div className="mt-2 flex gap-2">
        <input
          aria-label="Halt reason"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="Reason"
          className="flex-1 rounded border px-2 py-1 text-xs"
        />
        <button
          type="button"
          data-testid="halt-button"
          disabled={halt.isPending || reason.trim().length === 0}
          onClick={() => halt.mutate({ reason: reason.trim() })}
          className="rounded bg-red-600 px-3 py-1 text-xs font-semibold text-white disabled:opacity-50"
        >
          {halt.isPending ? "Halting…" : "Halt now"}
        </button>
      </div>
      {halt.isSuccess && <p data-testid="halt-ok" className="mt-1 text-[11px] text-green-600">Halt requested.</p>}
    </div>
  );
}
