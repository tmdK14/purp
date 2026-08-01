"use client";
import React from "react";
import { useAgents } from "@/lib/live/hooks";

export default function Home() {
  const { data, isLoading, isError } = useAgents();
  return (
    <main className="mx-auto max-w-3xl p-6" data-testid="agents-home">
      <h1 className="text-lg font-semibold">Your live agents</h1>
      {isLoading && <p className="text-sm text-muted">Loading…</p>}
      {isError && <p className="text-sm text-muted">Sign in to view your agents.</p>}
      <ul className="mt-3 space-y-2">
        {(data ?? []).map((a) => (
          <li key={a.id} data-testid="agent-item" className="flex items-center justify-between rounded border p-2 text-sm">
            <span>Agent #{a.id} · {a.environment} · <span data-testid="agent-state">{a.display_state}</span></span>
            <a data-testid={`open-${a.id}`} href={`/agent?id=${a.id}`} className="rounded bg-black px-2 py-1 text-xs text-white">Open</a>
          </li>
        ))}
        {(data ?? []).length === 0 && !isLoading && (
          <li className="text-sm text-muted">No live agents yet. <a href="/create" className="underline">Create one</a>.</li>
        )}
      </ul>
    </main>
  );
}
