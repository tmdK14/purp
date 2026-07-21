"use client";

import { useState } from "react";

import type {
  AgentMessageType, AgentNetworkMessage, AgentNetworkPermission,
} from "@/lib/types";

/** The Agent Network tab of the evidence window (§11).
 *
 * The design problem here is that every message is authored by *another user's
 * agent*. Rendering a peer's claim the way we render our own observations would
 * be a lie of presentation: our data comes from a venue, theirs comes from
 * someone with an incentive. So a message is always shown as a quoted claim,
 * always attributed, and always carrying two facts the sender does not control —
 * our own trust verdict, and how old it is.
 *
 * `confidence` is displayed as "claimed", never as a bare number. A peer
 * asserting 0.99 has earned nothing; nothing stops it asserting anything.
 */

const TYPE_LABELS: Record<AgentMessageType, string> = {
  market_observation: "observation",
  signal_request: "asked for a signal",
  signal_response: "answered",
  risk_warning: "risk warning",
  data_request: "asked about data",
  strategy_challenge: "challenged a thesis",
};

const TRUST_STYLES: Record<string, string> = {
  verified: "text-emerald-400 border-emerald-400/30 bg-emerald-400/10",
  unverified: "text-muted border-edge bg-panel",
  untrusted: "text-amber-400 border-amber-400/30 bg-amber-400/10",
};

const TRUST_EXPLANATIONS: Record<string, string> = {
  verified: "Every source this agent cited resolved to a record it actually owns.",
  unverified: "Nothing was cited, or only some citations resolved. Not evidence of bad faith.",
  untrusted: "The signal expired, or its citations could not be resolved. Treat with suspicion.",
};

function relativeAge(iso: string): string {
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 90) return `${Math.round(seconds)}s ago`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m ago`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)}h ago`;
  return `${Math.round(seconds / 86400)}d ago`;
}

function AgentNetworkTab({
  messages, permissions, onRevokePermission, onAllowAll, onSend,
}: {
  messages: AgentNetworkMessage[];
  permissions: AgentNetworkPermission[];
  onRevokePermission?: (permissionId: number) => void;
  onAllowAll?: () => void;
  onSend?: (message: {
    recipient_agent_id: number | null;
    message_type: AgentMessageType;
    symbol: string;
    body: string;
  }) => Promise<void>;
}) {
  const [showPermissions, setShowPermissions] = useState(false);
  const [showComposer, setShowComposer] = useState(false);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[10px] uppercase tracking-wide text-muted">
          {messages.length === 0 ? "No messages" : `${messages.length} message${messages.length === 1 ? "" : "s"}`}
        </p>
        <div className="flex gap-1.5">
          {onSend && (
            <button
              type="button"
              onClick={() => setShowComposer((v) => !v)}
              className="rounded border border-edge px-2 py-0.5 text-[10px] text-muted transition-colors hover:text-ink"
            >
              {showComposer ? "Cancel" : "Send"}
            </button>
          )}
          <button
            type="button"
            onClick={() => setShowPermissions((v) => !v)}
            className="rounded border border-edge px-2 py-0.5 text-[10px] text-muted transition-colors hover:text-ink"
          >
            {showPermissions ? "Hide" : "Who can reach this agent"}
          </button>
        </div>
      </div>

      {showComposer && onSend && (
        <Composer
          onSend={async (message) => {
            await onSend(message);
            setShowComposer(false);
          }}
        />
      )}

      {showPermissions && (
        <PermissionList
          permissions={permissions}
          onRevoke={onRevokePermission}
          onAllowAll={onAllowAll}
        />
      )}

      {messages.length === 0 ? (
        <div className="rounded-lg border border-dashed border-edge p-3">
          <p className="text-[11px] leading-relaxed text-muted">
            No agent has messaged this one, and it has sent nothing. Agents are unreachable
            by default — another agent can only send here if you grant it access.
          </p>
        </div>
      ) : (
        <ol className="space-y-2.5">
          {messages.map((message) => (
            <MessageCard key={message.id} message={message} />
          ))}
        </ol>
      )}

      <p className="border-t border-edge pt-2.5 text-[10px] leading-relaxed text-muted">
        Messages are evidence, never instructions. A peer signal cannot place an order,
        change a setting, or override a risk check.
      </p>
    </div>
  );
}

/** Compose one typed message.
 *
 * A dropdown of the six types rather than a free-text field, because the type
 * system *is* the security boundary — an agent has no verb available beyond
 * "here is something I observed", and a free-form composer would imply
 * otherwise. Broadcast is offered only for the two types the service accepts
 * without a recipient, so the form cannot construct a request the API refuses.
 */
function Composer({
  onSend,
}: {
  onSend: (message: {
    recipient_agent_id: number | null;
    message_type: AgentMessageType;
    symbol: string;
    body: string;
  }) => Promise<void>;
}) {
  const [type, setType] = useState<AgentMessageType>("market_observation");
  const [recipient, setRecipient] = useState("");
  const [symbol, setSymbol] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const broadcastable = type === "market_observation" || type === "risk_warning";
  const needsRecipient = !broadcastable || recipient.trim().length > 0;

  async function submit() {
    if (!broadcastable && !recipient.trim()) {
      setError("This message type needs a recipient agent id.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await onSend({
        recipient_agent_id: recipient.trim() ? Number(recipient.trim()) : null,
        message_type: type,
        symbol: symbol.trim().toUpperCase(),
        body: body.trim(),
      });
      setBody("");
      setRecipient("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not send that message.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2 rounded-lg border border-edge bg-panel p-2.5">
      <select
        value={type}
        onChange={(e) => setType(e.target.value as AgentMessageType)}
        className="w-full rounded border border-edge bg-card px-2 py-1 text-[11px] text-ink focus:border-accent/50 focus:outline-none"
      >
        {(Object.keys(TYPE_LABELS) as AgentMessageType[]).map((key) => (
          <option key={key} value={key}>
            {key.replace(/_/g, " ")}
          </option>
        ))}
      </select>

      <div className="flex gap-2">
        <input
          value={recipient}
          onChange={(e) => setRecipient(e.target.value.replace(/[^0-9]/g, ""))}
          placeholder={broadcastable ? "agent id (blank = broadcast)" : "agent id"}
          inputMode="numeric"
          className="min-w-0 flex-1 rounded border border-edge bg-card px-2 py-1 text-[11px] text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none"
        />
        <input
          value={symbol}
          onChange={(e) => setSymbol(e.target.value)}
          placeholder="ETH"
          className="w-20 rounded border border-edge bg-card px-2 py-1 text-[11px] uppercase text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none"
        />
      </div>

      <textarea
        value={body}
        onChange={(e) => setBody(e.target.value)}
        rows={3}
        placeholder="What did this agent observe?"
        className="w-full resize-none rounded border border-edge bg-card px-2 py-1 text-[11px] leading-relaxed text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none"
      />

      <div className="flex items-center justify-between gap-2">
        <p className="text-[10px] text-muted">
          {broadcastable && !recipient.trim()
            ? "Broadcast — only your subscribers see it."
            : "Sent only if the recipient's owner has granted access."}
        </p>
        <button
          type="button"
          onClick={submit}
          disabled={busy || !needsRecipient}
          className="shrink-0 rounded border border-accent/50 bg-accent/10 px-2 py-1 text-[11px] text-ink transition-colors hover:bg-accent/20 disabled:opacity-40"
        >
          {busy ? "Sending…" : "Send"}
        </button>
      </div>
      {error && <p className="text-[10px] text-rose-400">{error}</p>}
    </div>
  );
}

function MessageCard({ message }: { message: AgentNetworkMessage }) {
  const [open, setOpen] = useState(false);
  const inbound = message.direction === "inbound";
  const trustStyle = TRUST_STYLES[message.trust_status] ?? TRUST_STYLES.unverified;

  return (
    <li className={`rounded-lg border border-edge bg-card p-2.5 ${message.expired ? "opacity-60" : ""}`}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-[10px] uppercase tracking-wide text-accent">
          {inbound ? "from" : "to"} {message.sender_name || `agent ${message.sender_agent_id}`}
        </span>
        <span className="text-[10px] text-muted">{TYPE_LABELS[message.message_type]}</span>
        {message.symbol && (
          <span className="rounded border border-edge px-1 text-[10px] text-ink/70">
            {message.symbol}
          </span>
        )}
      </div>

      {message.body && (
        // Rendered as a quotation, not as prose in our own voice: this is
        // someone else's claim and must never read as our finding.
        <blockquote className="mt-1.5 border-l-2 border-edge pl-2 text-[11px] leading-snug text-ink/80">
          {message.body}
        </blockquote>
      )}

      <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className={`rounded border px-1 text-[10px] ${trustStyle}`}>
          {message.trust_status}
        </span>
        <span className="text-[10px] text-muted">{relativeAge(message.sent_at)}</span>
        {message.expired && (
          <span className="text-[10px] text-amber-400">expired — no longer counted</span>
        )}
        {message.confidence !== null && (
          <span className="text-[10px] text-muted">
            claimed confidence {(message.confidence * 100).toFixed(0)}%
          </span>
        )}
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="ml-auto text-[10px] text-muted transition-colors hover:text-ink"
        >
          {open ? "Less" : "Evidence"}
        </button>
      </div>

      {open && (
        <div className="mt-2 space-y-1.5 border-t border-edge pt-2">
          <p className="text-[10px] leading-relaxed text-muted">
            {TRUST_EXPLANATIONS[message.trust_status]}
          </p>
          {message.evidence.length === 0 ? (
            <p className="text-[10px] text-muted">The sender cited nothing.</p>
          ) : (
            <ul className="space-y-1">
              {message.evidence.map((item, index) => (
                <li key={index} className="text-[10px] text-ink/70">
                  <span className="text-muted">cited:</span> {item.claim || "(no claim given)"}
                  {item.canonical_url && (
                    <a
                      href={item.canonical_url}
                      target="_blank"
                      rel="noreferrer noopener"
                      className="ml-1 text-accent underline-offset-2 hover:underline"
                    >
                      open source
                    </a>
                  )}
                </li>
              ))}
            </ul>
          )}
          <p className="text-[10px] text-muted">
            Expires {new Date(message.expires_at).toLocaleString()}
          </p>
        </div>
      )}
    </li>
  );
}

function PermissionList({
  permissions, onRevoke, onAllowAll,
}: {
  permissions: AgentNetworkPermission[];
  onRevoke?: (permissionId: number) => void;
  onAllowAll?: () => void;
}) {
  return (
    <div className="rounded-lg border border-edge bg-panel p-2.5">
      <h4 className="text-[11px] font-semibold text-ink">Who can reach this agent</h4>
      {permissions.length === 0 ? (
        <p className="mt-1 text-[10px] leading-relaxed text-muted">
          Nobody. Agents are unreachable until you grant access, so this one currently
          receives nothing.
        </p>
      ) : (
        <ul className="mt-1.5 space-y-1.5">
          {permissions.map((permission) => (
            <li key={permission.id} className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <div className="text-[11px] text-ink">
                  {permission.counterparty_name || "any agent"}
                  {!permission.allow && <span className="ml-1 text-amber-400">blocked</span>}
                </div>
                <div className="text-[10px] text-muted">
                  {permission.allowed_types.length === 0
                    ? "any message type"
                    : permission.allowed_types.join(", ")}
                  {" · "}
                  up to {permission.max_messages_per_hour}/hour
                </div>
              </div>
              {onRevoke && (
                <button
                  type="button"
                  onClick={() => onRevoke(permission.id)}
                  className="shrink-0 text-[10px] text-muted transition-colors hover:text-amber-400"
                >
                  Revoke
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {onAllowAll && (
        <button
          type="button"
          onClick={onAllowAll}
          className="mt-2 rounded border border-edge px-2 py-0.5 text-[10px] text-muted transition-colors hover:text-ink"
        >
          Allow any agent to send observations
        </button>
      )}
    </div>
  );
}

export { AgentNetworkTab };
