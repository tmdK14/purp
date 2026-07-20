"use client";

import type { AgentActivity, AgentAlert } from "@/lib/types";

const SEVERITY_TONE: Record<string, string> = {
  info: "text-accent",
  warning: "text-amber-400",
  critical: "text-rose-400",
};

/** Runtime activity: short, evidence-backed summaries (§11).
 *
 * Deliberately not a reasoning trace. Each line states something that happened
 * and can be checked against a decision record — "gathering positions", "risk
 * check rejected", "position opened" — never what the agent was "thinking".
 */
function ActivityFeed({
  events, onSelectDecision,
}: {
  events: AgentActivity[];
  onSelectDecision?: (decisionId: number) => void;
}) {
  if (events.length === 0) {
    return <p className="text-xs text-muted">No runtime activity yet.</p>;
  }
  return (
    <ol className="space-y-2.5">
      {events.map((event) => (
        <li key={event.id} className="border-l border-edge pl-3">
          <div className={`text-[10px] uppercase tracking-wide ${SEVERITY_TONE[event.severity]}`}>
            {event.kind.replace(/_/g, " ")}
          </div>
          <div className="text-[10px] text-muted">
            {new Date(event.created_at).toLocaleString()}
          </div>
          <p className="mt-0.5 text-[11px] leading-snug text-ink/85">{event.summary}</p>
          {event.decision_id && onSelectDecision && (
            <button
              type="button"
              onClick={() => onSelectDecision(event.decision_id!)}
              className="mt-0.5 text-[10px] text-accent hover:underline"
            >
              See the decision →
            </button>
          )}
        </li>
      ))}
    </ol>
  );
}

function AlertList({ alerts }: { alerts: AgentAlert[] }) {
  if (alerts.length === 0) {
    return (
      <p className="text-xs text-muted">
        No alerts. Stale data, source failures, loss limits and drawdown breaches appear here.
      </p>
    );
  }
  return (
    <ul className="space-y-2">
      {alerts.map((alert) => (
        <li
          key={alert.id}
          className={`rounded-lg border p-2.5 ${
            alert.severity === "critical"
              ? "border-rose-500/40 bg-rose-500/5"
              : alert.severity === "warning"
                ? "border-amber-500/30 bg-amber-500/5"
                : "border-edge bg-card"
          }`}
        >
          <div className="flex items-baseline justify-between gap-2">
            <span className={`text-[10px] uppercase tracking-wide ${SEVERITY_TONE[alert.severity]}`}>
              {alert.alert_type.replace(/_/g, " ")}
            </span>
            <span className="text-[10px] text-muted">
              {new Date(alert.created_at).toLocaleString()}
            </span>
          </div>
          <p className="mt-0.5 text-[11px] leading-snug text-ink/85">{alert.message}</p>
        </li>
      ))}
    </ul>
  );
}

export { ActivityFeed, AlertList };
