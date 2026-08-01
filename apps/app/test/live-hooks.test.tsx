import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { useReadiness, useAgents } from "../lib/live/hooks";

const BASE = "http://localhost:8000";

function ReadinessProbe({ id }: { id: number }) {
  const { data } = useReadiness(id);
  if (!data) return <div>loading</div>;
  return (
    <div>
      <span data-testid="display">{data.display_state}</span>
      <ul>
        {data.blockers.map((b) => (
          <li key={b.code} data-testid="blocker">
            {b.code}:{b.status}:{b.blocked_required ? "REQ" : "opt"}
          </li>
        ))}
      </ul>
    </div>
  );
}

function AgentsProbe() {
  const { data } = useAgents();
  return <div data-testid="count">{data ? data.length : "loading"}</div>;
}

describe("live hooks via LiveProvider + MSW", () => {
  it("renders the authoritative readiness projection with per-blocker flags", async () => {
    render(
      <LiveProvider environment="mainnet">
        <ReadinessProbe id={1} />
      </LiveProvider>
    );
    await waitFor(() => expect(screen.getByTestId("display")).toHaveTextContent("MAINNET_BLOCKED"));
    const blockers = screen.getAllByTestId("blocker").map((n) => n.textContent);
    expect(blockers).toContain("SIGNING_DOMAIN_VERIFICATION:BLOCKED:REQ");
    expect(blockers).toContain("EMAIL_VERIFIED:PENDING:opt");
  });

  it("lists only owned agents from the API", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents`, () =>
        HttpResponse.json([
          { id: 5, environment: "testnet", lifecycle_state: "DRAFT", display_state: "DRAFT", created_at: "2026-08-02T00:00:00Z", updated_at: "2026-08-02T00:00:00Z" },
        ])
      )
    );
    render(
      <LiveProvider>
        <AgentsProbe />
      </LiveProvider>
    );
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("1"));
  });
});
