"use client";

import { useState } from "react";

import { ActivityFeed, AlertList } from "@/components/launchpad/activity-feed";
import { AgentNetworkTab } from "@/components/launchpad/agent-network";
import { SourceList } from "@/components/launchpad/source-list";
import type {
  AgentActivity, AgentAlert, AgentConversationMessage, AgentDetail, AgentMessageType,
  AgentNetworkMessage, AgentNetworkPermission, AgentSource,
} from "@/lib/types";

type Tab = "sources" | "activity" | "network" | "alerts";

const TABS: { id: Tab; label: string }[] = [
  { id: "sources", label: "Sources" },
  { id: "activity", label: "Activity" },
  { id: "network", label: "Network" },
  { id: "alerts", label: "Alerts" },
];

/** The evidence window (§11). All four tabs are live.
 *
 * Network arrives with Phase 6. Its messages are authored by other users'
 * agents, so that tab renders them as attributed, quoted claims carrying our own
 * trust verdict — never in the same voice as our own observations.
 */
function EvidencePanel({
  agent, messages, activity, alerts, networkMessages, networkPermissions,
  onAddSource, onUploadSource, onDeleteSource, onSelectDecision,
  onRevokePermission, onAllowAll, onSendNetworkMessage, busy,
}: {
  agent: AgentDetail | null;
  messages: AgentConversationMessage[];
  activity: AgentActivity[];
  alerts: AgentAlert[];
  networkMessages?: AgentNetworkMessage[];
  networkPermissions?: AgentNetworkPermission[];
  onAddSource: (type: string, value: string, title: string) => Promise<void>;
  onUploadSource: (file: File) => Promise<void>;
  onDeleteSource: (id: number) => void;
  onSelectDecision?: (decisionId: number) => void;
  onRevokePermission?: (permissionId: number) => void;
  onAllowAll?: () => void;
  onSendNetworkMessage?: (message: {
    recipient_agent_id: number | null;
    message_type: AgentMessageType;
    symbol: string;
    body: string;
  }) => Promise<void>;
  busy: boolean;
}) {
  const [tab, setTab] = useState<Tab>("sources");

  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 border-b border-edge">
        {TABS.map((entry) => (
          <button
            key={entry.id}
            type="button"
            onClick={() => setTab(entry.id)}
            className={`flex-1 px-2 py-2 text-xs transition-colors ${
              tab === entry.id
                ? "border-b-2 border-accent text-ink"
                : "border-b-2 border-transparent text-muted hover:text-ink"
            }`}
          >
            {entry.label}
            {entry.id === "sources" && agent?.sources.length ? ` (${agent.sources.length})` : ""}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto p-3">
        {tab === "sources" && (
          <SourceList
            sources={agent?.sources ?? []}
            onAdd={onAddSource}
            onUpload={onUploadSource}
            onDelete={onDeleteSource}
            busy={busy}
          />
        )}
        {tab === "activity" && (
          <div className="space-y-4">
            {/* Runtime activity leads: once an agent is deployed, what it is
                doing now matters more than how it was designed. */}
            {activity.length > 0 && (
              <ActivityFeed events={activity} onSelectDecision={onSelectDecision} />
            )}
            {activity.length > 0 && (
              <p className="border-t border-edge pt-3 text-[10px] uppercase tracking-wide text-muted">
                Design history
              </p>
            )}
            <Activity messages={messages} sources={agent?.sources ?? []} />
          </div>
        )}
        {tab === "network" && (
          <AgentNetworkTab
            messages={networkMessages ?? []}
            permissions={networkPermissions ?? []}
            onRevokePermission={onRevokePermission}
            onAllowAll={onAllowAll}
            onSend={onSendNetworkMessage}
          />
        )}
        {tab === "alerts" && <AlertList alerts={alerts} />}
      </div>
    </div>
  );
}

function Activity({
  messages, sources,
}: { messages: AgentConversationMessage[]; sources: AgentSource[] }) {
  const events = [
    ...messages
      .filter((m) => m.action)
      .map((m) => ({
        at: m.created_at,
        label: m.action.replace(/_/g, " "),
        detail: m.content.slice(0, 160),
      })),
    ...sources.map((s) => ({
      at: s.created_at,
      label: `source attached · ${s.source_type}`,
      detail: s.title,
    })),
  ].sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime());

  if (events.length === 0) {
    return <p className="text-xs text-muted">No activity yet.</p>;
  }

  return (
    <ol className="space-y-2.5">
      {events.map((event, index) => (
        <li key={`${event.at}-${index}`} className="border-l border-edge pl-3">
          <div className="text-[10px] uppercase tracking-wide text-accent">{event.label}</div>
          <div className="text-[10px] text-muted">{new Date(event.at).toLocaleString()}</div>
          {event.detail && (
            <p className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-ink/70">
              {event.detail}
            </p>
          )}
        </li>
      ))}
    </ol>
  );
}

export { EvidencePanel };
