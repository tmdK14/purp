import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, act } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { useAgents } from "../lib/live/hooks";

const BASE = "http://localhost:8000";

function AgentsProbe() {
  const { data, fetchStatus } = useAgents();
  return (
    <div>
      <span data-testid="count">{data ? data.length : "none"}</span>
      <span data-testid="fetch">{fetchStatus}</span>
      <span data-testid="names">{(data ?? []).map((a) => a.id).join(",")}</span>
    </div>
  );
}

function setIdentity(token: string | null, address: string) {
  if (token === null) window.localStorage.removeItem("purp_session");
  else window.localStorage.setItem("purp_session", token);
  window.localStorage.setItem("purp_address", address);
  window.dispatchEvent(new Event("purp:session-changed"));
}

describe("app-shell session/cache safety", () => {
  it("issues NO live-agent request before a session exists", async () => {
    window.localStorage.removeItem("purp_session");
    let called = 0;
    server.use(
      http.get(`${BASE}/v1/live/agents`, () => {
        called++;
        return HttpResponse.json([]);
      })
    );
    render(
      <LiveProvider>
        <AgentsProbe />
      </LiveProvider>
    );
    // Query is disabled without a session; fetchStatus is idle and no call made.
    await waitFor(() => expect(screen.getByTestId("fetch")).toHaveTextContent("idle"));
    expect(called).toBe(0);
    expect(screen.getByTestId("count")).toHaveTextContent("none");
  });

  it("clears cached data on logout so it never survives (user A -> logout -> user B)", async () => {
    let who = "A";
    server.use(
      http.get(`${BASE}/v1/live/agents`, () =>
        HttpResponse.json(
          who === "A"
            ? [{ id: 1, environment: "testnet", lifecycle_state: "DRAFT", display_state: "DRAFT", created_at: "t", updated_at: "t" }]
            : [{ id: 99, environment: "testnet", lifecycle_state: "ACTIVE", display_state: "ACTIVE", created_at: "t", updated_at: "t" }]
        )
      )
    );
    setIdentity("tok-A", "0xA");
    render(
      <LiveProvider>
        <AgentsProbe />
      </LiveProvider>
    );
    await waitFor(() => expect(screen.getByTestId("names")).toHaveTextContent("1"));
    // Logout then log in as user B.
    who = "B";
    act(() => setIdentity(null, ""));
    act(() => setIdentity("tok-B", "0xB"));
    // B sees ONLY B's data; A's agent (1) is gone.
    await waitFor(() => expect(screen.getByTestId("names")).toHaveTextContent("99"));
    expect(screen.getByTestId("names")).not.toHaveTextContent("1");
  });

  it("clears cache when switching authenticated wallet (primary -> secondary)", async () => {
    const seen: string[] = [];
    server.use(
      http.get(`${BASE}/v1/live/agents`, ({ request }) => {
        seen.push(request.headers.get("authorization") ?? "");
        return HttpResponse.json([]);
      })
    );
    setIdentity("tok-1", "0xprimary");
    render(
      <LiveProvider>
        <AgentsProbe />
      </LiveProvider>
    );
    await waitFor(() => expect(screen.getByTestId("fetch")).toHaveTextContent("idle"));
    act(() => setIdentity("tok-1", "0xsecondary")); // same session token, new wallet
    // Identity changed -> cache cleared -> a fresh fetch occurs for the new wallet.
    await waitFor(() => expect(seen.length).toBeGreaterThanOrEqual(2));
  });

  it("does not swallow a 401 session-expiry", async () => {
    const onExpire = vi.fn();
    server.use(
      http.get(`${BASE}/v1/live/agents`, () =>
        HttpResponse.json({ error: { code: "AUTHENTICATION_REQUIRED", message: "x" } }, { status: 401 })
      )
    );
    setIdentity("tok-x", "0xx");
    render(
      <LiveProvider onSessionExpired={onExpire}>
        <AgentsProbe />
      </LiveProvider>
    );
    await waitFor(() => expect(onExpire).toHaveBeenCalled());
  });
});
