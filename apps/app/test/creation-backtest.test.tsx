import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { Backtest } from "../features/live-agents/backtest";
import { CreationFlow } from "../features/live-agents/creation-flow";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="testnet">{ui}</LiveProvider>;

function agentApi(overrides: Record<string, unknown> = {}) {
  server.use(
    http.get(`${BASE}/v1/live/agents/1`, () =>
      HttpResponse.json({ id: 1, environment: "testnet", state: { lifecycle_state: "DRAFT", readiness_state: "BLOCKED", display_state: "DRAFT", environment: "testnet" }, active_strategy_version_id: null, active_mandate_version_id: null, venue_account_index: null, created_at: "t", updated_at: "t", ...overrides })
    ),
    http.get(`${BASE}/v1/live/agents/1/strategy-versions`, () => HttpResponse.json([])),
    http.get(`${BASE}/v1/live/agents/1/readiness`, () =>
      HttpResponse.json({ lifecycle_state: "DRAFT", readiness_state: "BLOCKED", display_state: "MAINNET_BLOCKED", environment: "testnet", snapshot_version: "s", blockers: [] })
    ),
    http.get(`${BASE}/v1/live/agents/1/backtests`, () => HttpResponse.json([]))
  );
}

describe("Backtest", () => {
  it("always shows the mandatory historical / non-predictive labels", async () => {
    agentApi();
    render(wrap(<Backtest agentId={1} />));
    const labels = await screen.findByTestId("backtest-labels");
    expect(labels).toHaveTextContent(/historical data only/i);
    expect(labels).toHaveTextContent(/not predictive/i);
    expect(labels).toHaveTextContent(/not a promise or guarantee/i);
  });

  it("runs a backtest and shows results labeled historical (never expected performance)", async () => {
    let ran = false;
    server.use(
      http.get(`${BASE}/v1/live/agents/1/backtests`, () =>
        HttpResponse.json(ran ? [{ id: 3, status: "PENDING", is_historical: true, based_on_past_data: true, not_live_execution: true, not_a_prediction: true, not_a_guarantee: true, result_summary: null, created_at: "t" }] : [])
      ),
      http.post(`${BASE}/v1/live/agents/1/backtests`, () => { ran = true; return HttpResponse.json({ id: 3, status: "PENDING", is_historical: true, based_on_past_data: true, not_live_execution: true, not_a_prediction: true, not_a_guarantee: true, result_summary: null, created_at: "t" }, { status: 201 }); })
    );
    render(wrap(<Backtest agentId={1} />));
    await userEvent.click(screen.getByTestId("run-backtest"));
    await waitFor(() => expect(screen.getByTestId("backtest-result")).toBeInTheDocument());
    expect(screen.getByTestId("historical-flag")).toHaveTextContent(/not a prediction/i);
  });
});

describe("CreationFlow", () => {
  it("derives progress from authoritative records (restart-safe)", async () => {
    agentApi({ active_strategy_version_id: 7, active_mandate_version_id: 3, venue_account_index: 2 });
    render(wrap(<CreationFlow agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("has-strategy")).toHaveTextContent("yes"));
    expect(screen.getByTestId("has-mandate")).toHaveTextContent("yes");
    expect(screen.getByTestId("provisioned")).toHaveTextContent("yes");
    // Staged navigation is present.
    expect(screen.getByTestId("stage-activation")).toBeInTheDocument();
  });

  it("shows no progress for a fresh draft", async () => {
    agentApi();
    render(wrap(<CreationFlow agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("has-mandate")).toHaveTextContent("no"));
    expect(screen.getByTestId("provisioned")).toHaveTextContent("no");
  });
});
