"use client";

import { useCallback, useEffect, useState } from "react";

import { API_BASE } from "@/lib/api";
import type { AgentStatus, RouteTest, TestType } from "@/lib/types";

/** Wallet session, read from the same keys the execution page writes. */
export function useSession() {
  const [token, setToken] = useState("");
  const [address, setAddress] = useState("");
  const [ready, setReady] = useState(false);

  useEffect(() => {
    setToken(localStorage.getItem("purp_session") || "");
    setAddress(localStorage.getItem("purp_address") || "");
    setReady(true);
  }, []);

  return { token, address, ready };
}

/** Panel widths, persisted so the workspace comes back the way it was left. */
export function usePanelSizes(key: string, initial: [number, number]) {
  const [sizes, setSizes] = useState<[number, number]>(initial);

  useEffect(() => {
    const saved = localStorage.getItem(key);
    if (!saved) return;
    try {
      const parsed = JSON.parse(saved);
      if (Array.isArray(parsed) && parsed.length === 2) setSizes([parsed[0], parsed[1]]);
    } catch {
      /* a corrupt value just means the defaults; not worth surfacing */
    }
  }, [key]);

  const persist = useCallback(
    (next: [number, number]) => {
      setSizes(next);
      localStorage.setItem(key, JSON.stringify(next));
    },
    [key],
  );

  return [sizes, persist] as const;
}

/** SSE stream of workspace activity.
 *
 * `EventSource` cannot set an Authorization header, so something has to travel
 * in the URL — and URLs reach access logs, proxy telemetry and browser history.
 * The session token must never be that something: it is long-lived and fully
 * privileged. Instead an authenticated request mints a single-use ticket that
 * is valid for a minute and reads one agent, and *that* goes in the URL.
 *
 * Because a ticket is spent on connect, reconnecting requires minting a new
 * one — which is why the reconnect path re-runs the whole open, rather than
 * letting EventSource retry against a URL that no longer authenticates.
 */
export function useAgentStream(agentId: number | null, token: string, onMessage: () => void) {
  useEffect(() => {
    if (!agentId || !token) return;

    let source: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout> | null = null;
    let cancelled = false;
    let attempt = 0;

    async function open() {
      if (cancelled) return;
      try {
        const response = await fetch(
          `${API_BASE}/launchpad/agents/${agentId}/stream-ticket`,
          { method: "POST", headers: { Authorization: `Bearer ${token}` } },
        );
        if (!response.ok) throw new Error(`ticket ${response.status}`);
        const { ticket } = (await response.json()) as { ticket: string };
        if (cancelled) return;

        source = new EventSource(
          `${API_BASE}/launchpad/agents/${agentId}/stream?ticket=${encodeURIComponent(ticket)}`,
        );
        source.addEventListener("message", () => {
          attempt = 0; // a delivered message proves the stream is healthy
          onMessage();
        });
        source.onerror = () => {
          source?.close();
          source = null;
          if (cancelled) return;
          // Backoff capped at 30s. A dropped stream is not worth surfacing —
          // the workspace still works through ordinary requests, it just stops
          // updating on its own — but it is worth quietly recovering from.
          attempt += 1;
          retry = setTimeout(open, Math.min(30_000, 1_000 * 2 ** Math.min(attempt, 5)));
        };
      } catch {
        if (cancelled) return;
        attempt += 1;
        retry = setTimeout(open, Math.min(30_000, 1_000 * 2 ** Math.min(attempt, 5)));
      }
    }

    open();
    return () => {
      cancelled = true;
      if (retry) clearTimeout(retry);
      source?.close();
    };
  }, [agentId, token, onMessage]);
}

export const STATUS_LABEL: Record<AgentStatus, string> = {
  draft: "Draft",
  profiling: "Interpreting goal",
  routing: "Designing routes",
  testing: "Testing",
  ready: "Ready to deploy",
  paper: "Paper trading",
  live: "Live",
  paused: "Paused",
  failed: "Failed",
};

export const STATUS_TONE: Record<AgentStatus, string> = {
  draft: "text-muted",
  profiling: "text-accent",
  routing: "text-accent",
  testing: "text-amber-400",
  ready: "text-emerald-400",
  paper: "text-sky-400",
  live: "text-emerald-400",
  paused: "text-muted",
  failed: "text-rose-400",
};

/** Paper and live results must be unmistakably distinct (§2). */
export const TEST_LABEL: Record<TestType, string> = {
  historical: "Historical simulation",
  replay: "Replay test",
  forward_paper: "Forward paper test",
};

export const TEST_BLURB: Record<TestType, string> = {
  historical: "Rules evaluated over collected history. Quickest signal, weakest evidence.",
  replay: "Reconstructed using only what was observable at each decision point.",
  forward_paper: "Run against live data with no capital at risk.",
};

export function pct(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(value)) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function usd(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return "—";
  return `$${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
}

/** The single most recent test, or null. */
export function latestTest(tests: RouteTest[]): RouteTest | null {
  if (!tests?.length) return null;
  return [...tests].sort(
    (a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
  )[0];
}
