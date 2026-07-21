"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

import type { AgentConversationMessage } from "@/lib/types";

const ACTION_LABEL: Record<string, string> = {
  profile_updated: "Updated its interpretation",
  routes_generated: "Proposed routes",
  route_revised: "Revised a route",
  route_approved: "Route approved",
  controls_updated: "Controls updated",
  error: "Something went wrong",
};

/** The conversation is the primary interface (§1); the workspace reacts to it.
 *
 * Messages are server-backed, so leaving and returning restores the thread. The
 * user's own turn renders optimistically and is reconciled when the server
 * echoes it back — the send is idempotent on a client id, so a retry cannot
 * duplicate it.
 */
function ConversationPanel({
  messages, onSend, busy, disabled,
}: {
  messages: AgentConversationMessage[];
  onSend: (content: string) => Promise<void>;
  busy: boolean;
  disabled?: boolean;
}) {
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<string[]>([]);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, pending.length]);

  // Drop the optimistic copy once the server's version of it arrives.
  useEffect(() => {
    if (!pending.length) return;
    setPending((queue) => queue.filter((text) => !messages.some((m) => m.content === text)));
  }, [messages, pending.length]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const content = draft.trim();
    if (!content || busy) return;
    setDraft("");
    setPending((queue) => [...queue, content]);
    try {
      await onSend(content);
    } catch {
      setPending((queue) => queue.filter((text) => text !== content));
      setDraft(content);
    }
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex-1 space-y-3 overflow-y-auto p-3">
        {messages.length === 0 && pending.length === 0 && (
          <p className="text-sm text-muted">
            Describe what you want to change and the agent will revise its interpretation.
          </p>
        )}
        {messages.map((message) => (
          <Bubble key={message.id} role={message.role} action={message.action}>
            {message.content}
          </Bubble>
        ))}
        {pending.map((text) => (
          <Bubble key={`pending-${text}`} role="user" pending>
            {text}
          </Bubble>
        ))}
        {busy && (
          <p className="text-xs text-muted" aria-live="polite">
            Thinking…
          </p>
        )}
        <div ref={endRef} />
      </div>

      <form onSubmit={submit} className="border-t border-edge p-3">
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) submit(e as unknown as FormEvent);
          }}
          rows={3}
          disabled={disabled}
          placeholder="e.g. Make Route A more conservative, or ignore wallets under 90 days old"
          className="w-full resize-none rounded-md border border-edge bg-panel p-2.5 text-sm text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none disabled:opacity-50"
        />
        <button
          type="submit"
          disabled={busy || disabled || !draft.trim()}
          className="mt-2 w-full rounded-md border border-accent/50 bg-accent/10 px-3 py-1.5 text-sm text-ink transition-colors hover:bg-accent/20 disabled:cursor-not-allowed disabled:opacity-40"
        >
          Send
        </button>
      </form>
    </div>
  );
}

function Bubble({
  role, children, action, pending,
}: {
  role: string; children: React.ReactNode; action?: string; pending?: boolean;
}) {
  if (role === "system") {
    return (
      <div className="rounded-md border border-edge bg-panel px-2.5 py-1.5 text-xs text-muted">
        {action && ACTION_LABEL[action] ? `${ACTION_LABEL[action]} — ` : ""}
        {children}
      </div>
    );
  }
  const isUser = role === "user";
  return (
    <div className={isUser ? "flex justify-end" : ""}>
      <div
        className={`max-w-[92%] rounded-lg px-3 py-2 text-sm leading-relaxed ${
          isUser
            ? `border border-accent/30 bg-accent/10 text-ink ${pending ? "opacity-60" : ""}`
            : "border border-edge bg-card text-ink/90"
        }`}
      >
        {!isUser && action && ACTION_LABEL[action] && (
          <div className="mb-1 text-[10px] uppercase tracking-wide text-accent">
            {ACTION_LABEL[action]}
          </div>
        )}
        <p className="whitespace-pre-wrap">{children}</p>
      </div>
    </div>
  );
}

export { ConversationPanel };
