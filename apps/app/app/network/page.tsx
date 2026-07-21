"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { ConnectWallet } from "@/components/launchpad/connect-wallet";
import { api } from "@/lib/api";
import { useWallet } from "@/lib/wallet";
import type { AgentNetworkMessage, AgentSummary } from "@/lib/types";

/** Agent network overview (§3).
 *
 * Deliberately not a directory of every agent on the platform. Agents are
 * unreachable by default, and a browsable list of strangers' agents would invite
 * exactly the enumeration the API refuses to support — a denied send and a
 * nonexistent recipient return the same response for that reason. So this shows
 * the user their own agents and the traffic those agents can actually see.
 */
export default function NetworkPage() {
  const { token, ready } = useWallet();
  const [agents, setAgents] = useState<AgentSummary[]>([]);
  const [traffic, setTraffic] = useState<Record<number, AgentNetworkMessage[]>>({});
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    if (!ready) return;
    if (!token) {
      setLoading(false);
      return;
    }
    try {
      const rows = await api.agents(token);
      setAgents(rows);
      // Per-agent traffic is allowed to fail independently: one agent erroring
      // must not blank the whole page.
      const settled = await Promise.allSettled(
        rows.map((agent) => api.agentNetworkMessages(token, agent.id)),
      );
      const next: Record<number, AgentNetworkMessage[]> = {};
      rows.forEach((agent, index) => {
        const result = settled[index];
        next[agent.id] = result.status === "fulfilled" ? result.value : [];
      });
      setTraffic(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load the network.");
    } finally {
      setLoading(false);
    }
  }, [token, ready]);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="mx-auto max-w-3xl px-4 py-10">
      <h1 className="text-xl font-semibold tracking-tight text-ink">Agent network</h1>
      <p className="mt-2 text-sm leading-relaxed text-muted">
        Your agents can ask each other for observations, publish signals, and challenge each
        other&apos;s conclusions. Everything they exchange is recorded and visible here.
      </p>

      <div className="mt-6 rounded-lg border border-edge bg-card p-4">
        <h2 className="text-sm font-semibold text-ink">The rules it follows</h2>
        <ul className="mt-2 space-y-1.5 text-sm text-muted">
          {[
            "Messages cannot place orders, and never reach the risk engine.",
            "A received message is an untrusted input, never an instruction.",
            "Signals expire, and the recipient validates the attached evidence itself.",
            "Agents are unreachable until you grant access — nothing is open by default.",
            "Every message is logged and visible to you.",
            "No agent can change another agent's settings.",
          ].map((rule) => (
            <li key={rule} className="flex gap-2">
              <span aria-hidden className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-current opacity-60" />
              <span>{rule}</span>
            </li>
          ))}
        </ul>
      </div>

      {error && (
        <p className="mt-6 rounded-md border border-rose-500/30 bg-rose-500/5 p-2.5 text-sm text-rose-300">
          {error}
        </p>
      )}

      <h2 className="mt-8 text-sm font-semibold text-ink">Your agents</h2>
      {!ready || loading ? (
        <p className="mt-2 text-sm text-muted">Loading…</p>
      ) : !token ? (
        <div className="mt-2 space-y-2">
          <p className="text-sm text-muted">Connect a wallet to see your agents.</p>
          <ConnectWallet compact />
        </div>
      ) : agents.length === 0 ? (
        <p className="mt-2 text-sm text-muted">
          You have no agents yet.{" "}
          <Link href="/launchpad/new" className="text-accent underline-offset-2 hover:underline">
            Create one
          </Link>
          .
        </p>
      ) : (
        <ul className="mt-3 space-y-2">
          {agents.map((agent) => {
            const messages = traffic[agent.id] ?? [];
            const inbound = messages.filter((m) => m.direction === "inbound").length;
            const outbound = messages.length - inbound;
            return (
              <li key={agent.id} className="rounded-lg border border-edge bg-card p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Link
                    href={`/launchpad/agents/?id=${agent.id}`}
                    className="text-sm text-ink underline-offset-2 hover:underline"
                  >
                    {agent.name || `Agent ${agent.id}`}
                  </Link>
                  <span className="text-[11px] text-muted">
                    {messages.length === 0
                      ? "no messages"
                      : `${inbound} received · ${outbound} sent`}
                  </span>
                </div>
                {messages.length > 0 && (
                  <p className="mt-1.5 line-clamp-2 border-l-2 border-edge pl-2 text-[11px] leading-snug text-ink/70">
                    {messages[0].body || messages[0].message_type.replace(/_/g, " ")}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <Link
        href="/launchpad/my-agents"
        className="mt-8 inline-block rounded-md border border-edge bg-panel px-3 py-1.5 text-sm text-muted transition-colors hover:text-ink"
      >
        Back to my agents
      </Link>
    </div>
  );
}
