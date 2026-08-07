import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { RiskPanel } from "../features/live-agents/risk-panel";
import { Activation } from "../features/live-agents/activation";
import { CreationFee } from "../features/live-agents/creation-fee";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="mainnet">{ui}</LiveProvider>;

describe("RiskPanel (two-step)", () => {
  it("shows approved/effective/additional separately; a higher mandate alone doesn't raise effective", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/effective-risk`, () =>
        HttpResponse.json({ id: 1, mandate_version_id: 2, approved_limit: "9000", effective_limit: "5000", additional_awaiting_authorization: "4000", status: "active", created_at: "t" })
      )
    );
    render(wrap(<RiskPanel agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("approved-limit")).toHaveTextContent("9000"));
    expect(screen.getByTestId("effective-limit")).toHaveTextContent("5000");
    expect(screen.getByTestId("additional-awaiting")).toHaveTextContent("4000");
    expect(screen.getByTestId("not-deployed-note")).toBeInTheDocument();
  });

  it("authorizes additional risk deployment (step 2)", async () => {
    let deployed = false;
    server.use(
      http.get(`${BASE}/v1/live/agents/1/effective-risk`, () =>
        HttpResponse.json({ id: 1, mandate_version_id: 2, approved_limit: "9000", effective_limit: "5000", additional_awaiting_authorization: "4000", status: "active", created_at: "t" })
      ),
      http.post(`${BASE}/v1/live/agents/1/risk-authorizations`, () => {
        deployed = true;
        return HttpResponse.json({ id: 5, mandate_version_id: 2, approved_limit: "9000", effective_limit: "9000", additional_awaiting_authorization: "0", status: "active", created_at: "t" }, { status: 201 });
      })
    );
    render(wrap(<RiskPanel agentId={1} />));
    await waitFor(() => screen.getByTestId("authorize-deploy"));
    await userEvent.click(screen.getByTestId("authorize-deploy"));
    await waitFor(() => expect(deployed).toBe(true));
  });
});

describe("Activation", () => {
  function api(readinessState: string) {
    server.use(
      http.get(`${BASE}/v1/live/agents/1`, () =>
        HttpResponse.json({ id: 1, environment: "mainnet", state: { lifecycle_state: "MAINNET_READY", readiness_state: readinessState, display_state: readinessState === "READY" ? "MAINNET_READY" : "MAINNET_BLOCKED", environment: "mainnet" }, active_strategy_version_id: 7, active_mandate_version_id: 3, venue_account_index: 1, created_at: "t", updated_at: "t" })
      ),
      http.get(`${BASE}/v1/live/agents/1/readiness`, () =>
        HttpResponse.json({ lifecycle_state: "MAINNET_READY", readiness_state: readinessState, display_state: readinessState === "READY" ? "MAINNET_READY" : "MAINNET_BLOCKED", environment: "mainnet", snapshot_version: "snap-1", blockers: [] })
      )
    );
  }

  it("keeps the activate button disabled while readiness is BLOCKED (no local override)", async () => {
    api("BLOCKED");
    render(wrap(<Activation agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("activation-status")).toHaveTextContent(/blocked/i));
    // Even if every confirmation is checked, activation stays disabled while blocked.
    for (const el of screen.getAllByRole("checkbox")) await userEvent.click(el);
    expect(screen.getByTestId("activate-button")).toBeDisabled();
  });

  it("submits immutable version refs + snapshot version with separate confirmations when READY", async () => {
    api("READY");
    let body: any = null;
    server.use(
      http.post(`${BASE}/v1/live/agents/1/activation`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ ok: true, operation_reference: "activation:1" });
      })
    );
    render(wrap(<Activation agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("activation-status")).toHaveTextContent(/satisfied/i));
    for (const el of screen.getAllByRole("checkbox")) await userEvent.click(el);
    await waitFor(() => expect(screen.getByTestId("activate-button")).not.toBeDisabled());
    await userEvent.click(screen.getByTestId("activate-button"));
    await waitFor(() => expect(body).not.toBeNull());
    expect(body.strategy_version_id).toBe(7);
    expect(body.mandate_version_id).toBe(3);
    expect(body.readiness_snapshot_version).toBe("snap-1");
    expect(Object.keys(body.confirmations).length).toBeGreaterThanOrEqual(10);
  });
});

describe("CreationFee", () => {
  it("shows 20 USDG separately and REFUND_OWED as 'Refund owed', never refunded; never live-ready", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/creation-fee`, () =>
        HttpResponse.json({ fee_intent_id: "fi", environment: "mainnet", amount_base_units: 20000000, latest_step: "FAILED", refund_owed: true, refunded: false, live_ready: false })
      )
    );
    render(wrap(<CreationFee agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("creation-fee")).toHaveTextContent("20 USDG"));
    expect(screen.getByTestId("fee-state")).toHaveTextContent("Refund owed");
    expect(screen.getByTestId("refund-owed")).toHaveTextContent(/not yet a completed refund/i);
    expect(screen.getByTestId("creation-fee")).not.toHaveTextContent("Refund completed");
    expect(screen.getByTestId("not-live-ready")).toBeInTheDocument();
  });
});
