"use client";
import React from "react";
import { useTimeline } from "@/lib/live/hooks";

const UNKNOWN_TEXT =
  "Execution result not yet known · new exposure blocked · reconciliation in progress";

/**
 * Execution timeline in backend event order with typed categories. Partial fills
 * and cancelled remainders are separate entries. An UNKNOWN event is NEVER shown
 * as failed / cancelled / unfilled — it is presented as outcome-unknown with new
 * exposure blocked and reconciliation underway.
 */
export function ExecutionTimeline({ agentId }: { agentId: number }) {
  const { data, isLoading, isError } = useTimeline(agentId);
  if (isLoading) return <div data-testid="timeline-loading">Loading timeline…</div>;
  if (isError || !data) return <div data-testid="timeline-error">Timeline unavailable.</div>;

  return (
    <ol data-testid="timeline" aria-label="Execution timeline" className="space-y-1">
      {data.events.map((e, i) => (
        <li
          key={i}
          data-testid="timeline-event"
          data-event-type={e.event_type}
          data-unknown={e.unknown_execution ? "true" : "false"}
          className="text-xs"
        >
          <time dateTime={e.occurred_at} className="text-muted">
            {new Date(e.occurred_at).toISOString().slice(11, 19)}
          </time>{" "}
          <span className="font-medium">{e.event_type}</span> —{" "}
          {e.unknown_execution ? (
            <span data-testid="unknown-text" className="text-amber-700">
              {UNKNOWN_TEXT}
            </span>
          ) : (
            <span>{e.summary}</span>
          )}
        </li>
      ))}
    </ol>
  );
}
