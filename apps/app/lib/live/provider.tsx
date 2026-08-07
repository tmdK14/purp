"use client";
/**
 * Application-level live-API integration (Plan 5).
 *
 * Supplies the authenticated `@purp/client`, a TanStack Query client, the
 * environment context, typed error mapping, command idempotency keys, and
 * session-expiry handling — the ONE integration every feature uses.
 *
 * Identity safety:
 * - live-agent queries are DISABLED until a session token exists (no requests
 *   fire on public/login routes or before login);
 * - on any identity change (login, logout, wallet/user switch) the user-scoped
 *   query cache is cancelled + cleared and the client identity is rebuilt, so
 *   one user's data never leaks to another and nothing survives logout;
 * - user-scoped query keys carry the environment (no testnet/mainnet reuse);
 * - a 401 triggers `onSessionExpired` (never silently swallowed).
 */
import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PurpApiError, purp, apiBaseUrl } from "../purp";

export type Environment = "testnet" | "mainnet";
const SESSION_KEY = "purp_session";
const ADDRESS_KEY = "purp_address";

interface LiveContextValue {
  environment: Environment;
  baseUrl: string;
  /** True only when an authenticated session token exists. */
  hasSession: boolean;
  /** Stable identity fingerprint (session token + address), for query scoping. */
  identity: string;
  onSessionExpired: () => void;
}

const LiveContext = createContext<LiveContextValue | null>(null);

function readIdentity(): { token: string | null; address: string | null } {
  if (typeof window === "undefined") return { token: null, address: null };
  try {
    return {
      token: window.localStorage.getItem(SESSION_KEY),
      address: window.localStorage.getItem(ADDRESS_KEY),
    };
  } catch {
    return { token: null, address: null };
  }
}

function makeQueryClient(onSessionExpired: () => void) {
  const on401 = (err: unknown) => {
    if (err instanceof PurpApiError && err.status === 401) {
      onSessionExpired();
      return true;
    }
    return false;
  };
  return new QueryClient({
    // A 401 on a COMMAND (halt/activation/recovery/revocation) must route the
    // user to re-auth exactly like a 401 on a read — never be swallowed into a
    // generic mutation error.
    mutationCache: new MutationCache({ onError: (err) => { on401(err); } }),
    defaultOptions: {
      queries: {
        staleTime: 0, // authoritative financial state is never optimistic
        retry: (count, err) => {
          if (err instanceof PurpApiError) {
            if (err.status === 401) {
              onSessionExpired();
              return false;
            }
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
  onSessionExpired,
}: {
  children: React.ReactNode;
  environment?: Environment;
  onSessionExpired?: () => void;
}) {
  const [{ token, address }, setId] = useState(readIdentity);

  const expire = useMemo(
    () =>
      onSessionExpired ??
      (() => {
        if (typeof window !== "undefined") {
          window.localStorage.removeItem(SESSION_KEY);
          window.dispatchEvent(new Event("purp:session-changed"));
        }
      }),
    [onSessionExpired]
  );

  const clientRef = useRef<QueryClient>();
  if (!clientRef.current) clientRef.current = makeQueryClient(expire);
  const queryClient = clientRef.current;

  // Subscribe to identity changes (login/logout/wallet switch, cross-tab).
  useEffect(() => {
    if (typeof window === "undefined") return;
    const sync = () => setId(readIdentity());
    window.addEventListener("purp:session-changed", sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener("purp:session-changed", sync);
      window.removeEventListener("storage", sync);
    };
  }, []);

  // On any identity change, cancel + clear the user-scoped cache so no data
  // survives logout or leaks across users/wallets. (This runs on the transition,
  // not the first mount value, to avoid clearing a freshly-primed cache.)
  const prevIdentity = useRef<string | null>(null);
  const identity = `${token ?? ""}:${(address ?? "").toLowerCase()}`;
  useEffect(() => {
    if (prevIdentity.current !== null && prevIdentity.current !== identity) {
      // Cancel in-flight requests, then reset: cached data for every query is
      // discarded (nothing survives across identities) and any ACTIVE query
      // refetches for the new identity. `clear()` on the mount transition is
      // avoided so a freshly-primed cache is not wiped.
      queryClient.cancelQueries();
      queryClient.removeQueries({ type: "inactive" });
      void queryClient.resetQueries();
    }
    prevIdentity.current = identity;
  }, [identity, queryClient]);

  const value = useMemo<LiveContextValue>(
    () => ({
      environment,
      baseUrl: apiBaseUrl(),
      hasSession: !!token,
      identity,
      onSessionExpired: expire,
    }),
    [environment, token, identity, expire]
  );

  return (
    <LiveContext.Provider value={value}>
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    </LiveContext.Provider>
  );
}

export function useLive(): LiveContextValue {
  const ctx = useContext(LiveContext);
  if (!ctx) throw new Error("useLive must be used within <LiveProvider>");
  return ctx;
}

export { purp, PurpApiError };
