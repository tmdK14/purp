"use client";
import React from "react";
import { useRecovery, useRequestRecovery } from "@/lib/live/hooks";

/**
 * Recovery uses the SERVER's five-minute observation state — a local countdown
 * can never authorize recovery. Automatic recovery visibly requires five
 * continuous healthy minutes; a failed observation resets the timer. Security/
 * credential/integrity/compliance incidents are manual-only. The UI never
 * performs a local resume transition.
 */
export function Recovery({ agentId }: { agentId: number }) {
  const { data, isLoading } = useRecovery(agentId);
  const request = useRequestRecovery(agentId);
  if (isLoading || !data) return <div data-testid="recovery-loading">Loading recovery…</div>;

  const elapsed = data.stability_seconds_elapsed;
  const required = data.stability_seconds_required || 300;
  const pct = Math.min(100, Math.round((elapsed / required) * 100));

  return (
    <section data-testid="recovery" aria-label="Recovery">
      <div className="text-xs">Mode: {data.mode}</div>
      <div className="mt-1">
        <div className="text-[11px] text-muted">
          Automatic recovery requires 5 continuous healthy minutes (server-observed):{" "}
          <span data-testid="stability-elapsed">
            {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")}
          </span>{" "}
          / 5:00
        </div>
        <div className="h-1 w-full bg-muted/20">
          <div className="h-1 bg-green-500" style={{ width: `${pct}%` }} data-testid="stability-bar" />
        </div>
      </div>
      {data.timer_reset && (
        <p data-testid="timer-reset" className="mt-1 text-[11px] text-amber-700">
          Timer reset — a failed observation restarted the 5-minute window.
        </p>
      )}
      <ul className="mt-2 space-y-0.5">
        {data.gates.map((g) => (
          <li key={g.code} data-testid="recovery-gate" data-satisfied={g.satisfied ? "true" : "false"} className="text-xs">
            {g.code}: {g.satisfied ? "ok" : "pending"}
          </li>
        ))}
      </ul>
      <div className="mt-2 flex gap-2">
        <button
          type="button"
          data-testid="request-manual"
          onClick={() => request.mutate({ mode: "manual" })}
          className="rounded border px-2 py-1 text-xs"
        >
          Request manual recovery
        </button>
        {!data.manual_only && (
          <button
            type="button"
            data-testid="request-automatic"
            onClick={() => request.mutate({ mode: "automatic" })}
            className="rounded border px-2 py-1 text-xs"
          >
            Enable automatic recovery
          </button>
        )}
      </div>
      {data.manual_only && (
        <p data-testid="manual-only" className="mt-1 text-[11px] text-red-600">
          Manual recovery only — security/credential/integrity/compliance incident.
        </p>
      )}
      <p className="mt-1 text-[11px] text-muted/70">Recovery is decided by the backend; this UI never resumes locally.</p>
    </section>
  );
}
