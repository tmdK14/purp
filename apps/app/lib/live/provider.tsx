"use client";
/**
 * Application-level live-API integration (Plan 5).
 *
 * Supplies the authenticated `@purp/client`, a TanStack Query client, the
 * environment context, typed error mapping, command idempotency keys, and
 * session-expiry handling — the ONE integration every feature uses. No
 * feature-specific fetch wrapper may bypass this.
 */
import React, { createContext, useContext, useMemo } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PurpApiError, purp, apiBaseUrl } from "../purp";

export type Environment = "testnet" | "mainnet";

interface LiveContextValue {
  environment: Environment;
  baseUrl: string;
  onSessionExpired: () => void;
}

const LiveContext = createContext<LiveContextValue | null>(null);

function makeQueryClient(onSessionExpired: () => void) {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // Authoritative financial state is never optimistic; always re-fetch.
        staleTime: 0,
        retry: (count, err) => {
          if (err instanceof PurpApiError) {
            if (err.status === 401) {
              onSessionExpired();
              return false;
            }
            // Do not retry typed business conflicts.
            if (err.status === 409 || err.status === 403 || err.status === 404) return false;
          }
          return count < 2;
        },
      },
      mutations: { retry: false },
    },
  });
}

export function LiveProvider({
  children,
  environment = "testnet",
  onSessionExpired = () => {
    if (typeof window !== "undefined") {
      window.localStorage.removeItem("purp_session");
      window.dispatchEvent(new Event("purp:session-changed"));
    }
  },
}: {
  children: React.ReactNode;
  environment?: Environment;
  onSessionExpired?: () => void;
}) {
  const client = useMemo(() => makeQueryClient(onSessionExpired), [onSessionExpired]);
  const value = useMemo<LiveContextValue>(
    () => ({ environment, baseUrl: apiBaseUrl(), onSessionExpired }),
    [environment, onSessionExpired]
  );
  return (
    <LiveContext.Provider value={value}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </LiveContext.Provider>
  );
}

export function useLive(): LiveContextValue {
  const ctx = useContext(LiveContext);
  if (!ctx) throw new Error("useLive must be used within <LiveProvider>");
  return ctx;
}

export { purp, PurpApiError };
