import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { Recovery } from "../features/live-agents/recovery";
import { Revocation } from "../features/live-agents/revocation";
import { Withdrawal } from "../features/live-agents/withdrawal";
import { Eligibility } from "../features/live-agents/eligibility";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="mainnet">{ui}</LiveProvider>;

describe("Recovery", () => {
  it("shows the server 5-minute stability and a reset; manual-only hides automatic", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/recovery`, () =>
        HttpResponse.json({ mode: "manual", stability_seconds_required: 300, stability_seconds_elapsed: 120, timer_reset: true, manual_only: true, gates: [{ code: "HEALTHY", satisfied: false }] })
      )
    );
    render(wrap(<Recovery agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("stability-elapsed")).toHaveTextContent("2:00"));
    expect(screen.getByTestId("timer-reset")).toBeInTheDocument();
    expect(screen.getByTestId("manual-only")).toBeInTheDocument();
    expect(screen.queryByTestId("request-automatic")).toBeNull(); // manual-only
  });

  it("requesting recovery does not resume the agent locally", async () => {
    let requested: any = null;
    server.use(
      http.get(`${BASE}/v1/live/agents/1/recovery`, () =>
        HttpResponse.json({ mode: "automatic", stability_seconds_required: 300, stability_seconds_elapsed: 300, timer_reset: false, manual_only: false, gates: [] })
      ),
      http.post(`${BASE}/v1/live/agents/1/recovery`, async ({ request }) => {
        requested = await request.json();
        return HttpResponse.json({ ok: true, operation_reference: "rec:1" });
      })
    );
    render(wrap(<Recovery agentId={1} />));
    await waitFor(() => screen.getByTestId("request-automatic"));
    await userEvent.click(screen.getByTestId("request-automatic"));
    await waitFor(() => expect(requested).toEqual({ mode: "automatic" }));
    // No local "ACTIVE" transition — the component only requests.
    expect(screen.getByTestId("recovery")).not.toHaveTextContent(/resumed|now active/i);
  });
});

describe("Revocation", () => {
  it("shows 'Pending user action' (never Revoked) with signer disabled", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/credentials/revocation`, () =>
        HttpResponse.json({ state: "REVOCATION_PENDING", user_action_required: true, venue_confirmed: false })
      )
    );
    render(wrap(<Revocation agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("revocation-state")).toHaveTextContent("Pending user action"));
    expect(screen.getByTestId("revocation-state")).not.toHaveTextContent("Revoked");
    expect(screen.getByTestId("pending-user-action")).toBeInTheDocument();
    expect(screen.getByTestId("signer-policy")).toHaveTextContent("disabled");
  });

  it("shows REVOKED only when venue-confirmed", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/credentials/revocation`, () =>
        HttpResponse.json({ state: "REVOKED", user_action_required: false, venue_confirmed: true })
      )
    );
    render(wrap(<Revocation agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("revocation-state")).toHaveTextContent("Revoked (venue-confirmed)"));
  });
});

describe("Withdrawal", () => {
  it("renders each blocking condition as a typed reason", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/withdrawal-readiness`, () =>
        HttpResponse.json({ ready: false, requires_manual_review: false, conditions: [
          { condition_code: "AGENT_HALTED", ok: false, current_value: "false", required_value: "true", manual_review: false },
          { condition_code: "POSITION_FLAT", ok: true, current_value: "true", required_value: "true", manual_review: false },
        ] })
      )
    );
    render(wrap(<Withdrawal agentId={1} />));
    await waitFor(() => expect(screen.getAllByTestId("withdrawal-condition")).toHaveLength(2));
    const halted = screen.getAllByTestId("withdrawal-condition").find((c) => c.textContent?.includes("AGENT_HALTED"))!;
    expect(halted.dataset.ok).toBe("false");
    expect(screen.getByTestId("withdrawal-overall")).toHaveTextContent(/not ready/i);
  });
});

describe("Eligibility", () => {
  it("fails closed and shows no detailed screening evidence", async () => {
    server.use(
      http.get(`${BASE}/v1/live/eligibility`, () =>
        HttpResponse.json({ state: "PROVIDER_UNAVAILABLE", reason_class: null, policy_version: null, expires_at: null, checked_at: null })
      )
    );
    render(wrap(<Eligibility />));
    await waitFor(() => expect(screen.getByTestId("eligibility-state")).toHaveTextContent("PROVIDER_UNAVAILABLE"));
    expect(screen.getByTestId("eligibility")).not.toHaveTextContent(/sanction|risk score|wallet risk/i);
  });
});
