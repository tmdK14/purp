"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { STATUS_LABEL, STATUS_TONE } from "@/lib/launchpad";
import { useWallet } from "@/lib/wallet";
import type { AgentSummary } from "@/lib/types";

export default function MyAgentsPage() {
  const { token, ready } = useWallet();
  const [agents, setAgents] = useState<AgentSummary[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!ready || !token) return;
    api
      .agents(token)
      .then(setAgents)
      .catch((err) => setError(err instanceof Error ? err.message : "Could not load agents."));
  }, [ready, token]);

  if (ready && !token) {
    return (
      <div className="mx-auto max-w-2xl px-4 py-16 text-center">
        <h1 className="text-lg font-semibold text-ink">Connect a wallet</h1>
        <p className="mt-2 text-sm text-muted">Your agents are tied to your wallet.</p>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-[1100px] px-4 py-10">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold tracking-tight text-ink">My agents</h1>
        <Link
          href="/launchpad/new"
          className="rounded-md border border-accent/50 bg-accent/10 px-3 py-1.5 text-sm text-ink transition-colors hover:bg-accent/20"
        >
          Create agent
        </Link>
      </header>

      {error && <p className="mt-6 text-sm text-rose-400">{error}</p>}

      {agents === null ? (
        <p className="mt-8 text-sm text-muted">Loading…</p>
      ) : agents.length === 0 ? (
        <div className="mt-8 rounded-lg border border-dashed border-edge p-10 text-center">
          <p className="text-sm text-ink">No agents yet.</p>
          <p className="mt-1 text-xs text-muted">
            Describe a goal and Purp will interpret it into a testable strategy.
          </p>
        </div>
      ) : (
        <ul className="mt-6 space-y-2">
          {agents.map((agent) => (
            <li key={agent.id}>
              <Link
                href={`/launchpad/agents/?id=${agent.id}`}
                className="block rounded-lg border border-edge bg-card p-4 transition-colors hover:border-accent/40"
              >
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h2 className="text-sm font-semibold text-ink">{agent.name}</h2>
                  <span className={`text-xs ${STATUS_TONE[agent.status]}`}>
                    {STATUS_LABEL[agent.status]}
                  </span>
                </div>
                <p className="mt-1.5 line-clamp-2 text-xs leading-relaxed text-muted">
                  {agent.goal_summary || agent.goal_text}
                </p>
                <p className="mt-2 text-[11px] text-muted">
                  {agent.route_count} route{agent.route_count === 1 ? "" : "s"} · updated{" "}
                  {new Date(agent.updated_at).toLocaleString()}
                </p>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
