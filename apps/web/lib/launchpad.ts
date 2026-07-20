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

/** SSE stream of workspace activity. EventSource cannot set headers, so the
 *  session token rides as a query parameter; the endpoint validates it exactly
 *  as it would a bearer token and the stream is read-only. */
export function useAgentStream(agentId: number | null, token: string, onMessage: () => void) {
  useEffect(() => {
    if (!agentId || !token) return;
    const source = new EventSource(
      `${API_BASE}/launchpad/agents/${agentId}/stream?token=${encodeURIComponent(token)}`,
    );
    source.addEventListener("message", () => onMessage());
    // A dropped stream is not an error worth showing: the workspace still works
    // through ordinary requests, it just stops updating on its own.
    source.onerror = () => source.close();
    return () => source.close();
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
