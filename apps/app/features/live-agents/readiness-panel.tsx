"use client";
import React from "react";
import { useReadiness } from "@/lib/live/hooks";

const STATUS_LABEL: Record<string, string> = {
  SATISFIED: "Satisfied",
  BLOCKED: "Blocked",
  PENDING: "Pending",
  STALE: "Stale",
  UNAVAILABLE: "Unavailable",
  NOT_APPLICABLE: "N/A",
};

/**
 * Renders the authoritative backend readiness snapshot. Every blocker is shown
 * separately with its status, evidence timestamp, whether it is a
 * BLOCKED_REQUIRED external gate, and whether user action is available.
 * Activation availability is NEVER inferred locally.
 */
export function ReadinessPanel({ agentId }: { agentId: number }) {
  const { data, isLoading, isError } = useReadiness(agentId);
  if (isLoading) return <div data-testid="readiness-loading">Loading readiness…</div>;
  if (isError || !data) return <div data-testid="readiness-error">Readiness unavailable.</div>;

  return (
    <section aria-label="Mainnet readiness" data-testid="readiness-panel">
      <header className="flex items-center gap-2">
        <h2 className="text-sm font-semibold">Readiness</h2>
        <span data-testid="display-state" className="rounded bg-muted/20 px-2 py-0.5 text-xs">
          {data.display_state}
        </span>
        <span className="text-xs text-muted">({data.readiness_state})</span>
      </header>
      <ul className="mt-2 space-y-1">
        {data.blockers.map((b) => (
          <li
            key={b.code}
            data-testid="blocker"
            data-code={b.code}
            data-status={b.status}
            className="flex items-center justify-between gap-3 text-xs"
          >
            <span>{b.code}</span>
            <span className="flex items-center gap-2">
              <span data-testid="blocker-status">{STATUS_LABEL[b.status] ?? b.status}</span>
              {b.blocked_required && (
                <span data-testid="blocked-required" className="rounded bg-red-500/15 px-1 text-red-600">
                  BLOCKED_REQUIRED
                </span>
              )}
              {b.user_action_available && (
                <span data-testid="user-action" className="rounded bg-blue-500/15 px-1 text-blue-600">
                  Action available
                </span>
              )}
              {b.last_checked && (
                <time className="text-muted/70" dateTime={b.last_checked}>
                  {new Date(b.last_checked).toISOString().slice(0, 10)}
                </time>
              )}
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-[11px] text-muted/70">
        Activation is controlled by the backend. Mainnet remains disabled while any
        BLOCKED_REQUIRED external gate is unresolved.
      </p>
    </section>
  );
}
