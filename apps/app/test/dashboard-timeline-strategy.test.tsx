import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { Dashboard } from "../features/live-agents/dashboard";
import { ExecutionTimeline } from "../features/live-agents/execution-timeline";
import { StrategyVersions } from "../features/live-agents/strategy-versions";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="mainnet">{ui}</LiveProvider>;

function dashboardApi(fresh: boolean) {
  server.use(
    http.get(`${BASE}/v1/live/agents/1`, () =>
      HttpResponse.json({ id: 1, environment: "mainnet", state: { lifecycle_state: "ACTIVE", readiness_state: "BLOCKED", display_state: "ACTIVE", environment: "mainnet" }, active_strategy_version_id: 7, active_mandate_version_id: 3, venue_account_index: 1, created_at: "t", updated_at: "t" })
    ),
    http.get(`${BASE}/v1/live/agents/1/balances`, () =>
      HttpResponse.json({ collateral: "1000.0", available_balance: "800.0", total_asset_value: "1010.0", observed_at: "t", reconciliation_fresh: fresh })
    ),
    http.get(`${BASE}/v1/live/agents/1/positions`, () =>
      HttpResponse.json([{ market: "BTC", signed_size: "1.5", avg_entry_price: "60000", position_value: "90000", unrealized_pnl: "125.0", liquidation_price: "40000", observed_at: "t" }])
    ),
    http.get(`${BASE}/v1/live/agents/1/orders`, () => HttpResponse.json([])),
    http.get(`${BASE}/v1/live/agents/1/fills`, () => HttpResponse.json([])),
    http.get(`${BASE}/v1/live/agents/1/fee-obligations`, () => HttpResponse.json([])),
    http.get(`${BASE}/v1/live/agents/1/effective-risk`, () =>
      HttpResponse.json({ id: 1, mandate_version_id: 3, approved_limit: "5000", effective_limit: "5000", additional_awaiting_authorization: "0", status: "active", created_at: "t" })
    )
  );
}

describe("Dashboard", () => {
  it("renders authoritative figures and separates realized vs unrealized PnL", async () => {
    dashboardApi(true);
    render(wrap(<Dashboard agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("collateral")).toHaveTextContent("1000.0"));
    expect(screen.getByTestId("available")).toHaveTextContent("800.0");
    expect(screen.getByTestId("effective-risk")).toHaveTextContent("5000");
    expect(screen.getByTestId("realized-pnl")).toHaveTextContent(/Realized PnL \(authoritative\)/);
    expect(screen.getByTestId("unrealized-pnl")).toHaveTextContent(/indicative/i);
    expect(screen.getByTestId("unrealized-pnl")).toHaveTextContent("BTC:125.0");
    expect(screen.queryByTestId("stale-banner")).toBeNull();
  });

  it("shows a stale reconciliation state instead of presenting figures as current", async () => {
    dashboardApi(false);
    render(wrap(<Dashboard agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("stale-banner")).toBeInTheDocument());
    expect(screen.getByTestId("reconciliation-fresh")).toHaveTextContent("stale");
  });
});

describe("ExecutionTimeline", () => {
  it("shows partial fill + cancelled remainder separately and UNKNOWN as not-failed", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/timeline`, () =>
        HttpResponse.json({
          events: [
            { event_type: "partial_fill", occurred_at: "2026-08-02T00:00:01Z", summary: "0.5 filled", unknown_execution: false, reference: "o1" },
            { event_type: "cancelled_remainder", occurred_at: "2026-08-02T00:00:02Z", summary: "0.5 cancelled", unknown_execution: false, reference: "o1" },
            { event_type: "unknown", occurred_at: "2026-08-02T00:00:03Z", summary: "", unknown_execution: true, reference: "o2" },
          ],
        })
      )
    );
    render(wrap(<ExecutionTimeline agentId={1} />));
    await waitFor(() => expect(screen.getAllByTestId("timeline-event")).toHaveLength(3));
    const events = screen.getAllByTestId("timeline-event");
    expect(events[0].dataset.eventType).toBe("partial_fill");
    expect(events[1].dataset.eventType).toBe("cancelled_remainder");
    const unknown = events[2];
    expect(unknown.dataset.unknown).toBe("true");
    expect(unknown).toHaveTextContent("Execution result not yet known");
    expect(unknown).toHaveTextContent("new exposure blocked");
    expect(unknown.textContent?.toLowerCase()).not.toContain("failed");
  });
});

describe("StrategyVersions", () => {
  it("creates a version with an Idempotency-Key and activates one", async () => {
    let created = false;
    let key: string | null = null;
    let activated: string | null = null;
    server.use(
      http.get(`${BASE}/v1/live/agents/1/strategy-versions`, () =>
        HttpResponse.json(created ? [{ id: 9, version_number: 1, version_label: "v1", content_hash: "abcdef12", activated_at: null, created_at: "t" }] : [])
      ),
      http.post(`${BASE}/v1/live/agents/1/strategy-versions`, ({ request }) => {
        created = true;
        key = request.headers.get("idempotency-key");
        return HttpResponse.json({ id: 9, version_number: 1, version_label: "v1", content_hash: "abcdef12", activated_at: null, created_at: "t" }, { status: 201 });
      }),
      http.post(`${BASE}/v1/live/agents/1/strategy-versions/9/activate`, () => {
        activated = "9";
        return HttpResponse.json({ ok: true, operation_reference: "activate:1:9" });
      })
    );
    render(wrap(<StrategyVersions agentId={1} />));
    await userEvent.type(screen.getByLabelText("Version label"), "v1");
    await userEvent.click(screen.getByTestId("create-version"));
    await waitFor(() => expect(key).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId("strategy-version")).toBeInTheDocument());
    await userEvent.click(screen.getByTestId("activate-9"));
    await waitFor(() => expect(activated).toBe("9"));
  });
});
