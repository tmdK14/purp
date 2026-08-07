import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { ReadinessPanel } from "../features/live-agents/readiness-panel";
import { KillSwitch } from "../features/live-agents/kill-switch";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="mainnet">{ui}</LiveProvider>;

describe("ReadinessPanel", () => {
  it("renders every blocker separately with status + BLOCKED_REQUIRED, and never infers activation", async () => {
    render(wrap(<ReadinessPanel agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("display-state")).toHaveTextContent("MAINNET_BLOCKED"));
    const blockers = screen.getAllByTestId("blocker");
    expect(blockers).toHaveLength(2);
    const external = blockers.find((b) => b.dataset.code === "SIGNING_DOMAIN_VERIFICATION")!;
    expect(external.dataset.status).toBe("BLOCKED");
    expect(external.querySelector('[data-testid="blocked-required"]')).toBeTruthy();
    const email = blockers.find((b) => b.dataset.code === "EMAIL_VERIFIED")!;
    expect(email.dataset.status).toBe("PENDING");
    expect(email.querySelector('[data-testid="user-action"]')).toBeTruthy();
  });
});

function emergency(overrides: Record<string, unknown>) {
  return http.get(`${BASE}/v1/live/agents/:id/emergency-status`, () =>
    HttpResponse.json({
      state: "ACTIVE",
      remaining_exposure: "0",
      current_emergency_slippage_bps: null,
      max_approved_slippage_bps: null,
      next_retry_at: null,
      signer_available: true,
      venue_available: true,
      stale_pricing: false,
      ...overrides,
    })
  );
}

describe("KillSwitch", () => {
  it("is visible while exposure remains and requests a halt", async () => {
    server.use(emergency({ remaining_exposure: "12.5" }));
    let haltBody: any = null;
    server.use(
      http.post(`${BASE}/v1/live/agents/:id/halt`, async ({ request }) => {
        haltBody = await request.json();
        return HttpResponse.json({ ok: true, operation_reference: "halt:1" });
      })
    );
    render(wrap(<KillSwitch agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("remaining-exposure")).toHaveTextContent("12.5"));
    expect(screen.getByTestId("kill-switch").dataset.visible).toBe("true");
    await userEvent.type(screen.getByLabelText("Halt reason"), "user stop");
    await userEvent.click(screen.getByTestId("halt-button"));
    await waitFor(() => expect(screen.getByTestId("halt-ok")).toBeInTheDocument());
    expect(haltBody).toEqual({ reason: "user stop" });
  });

  it("never shows a HALTED/flat label while exposure remains (shows 'Exposure remains')", async () => {
    server.use(emergency({ state: "EMERGENCY_EXIT_INCOMPLETE", remaining_exposure: "3.0" }));
    render(wrap(<KillSwitch agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("emergency-state")).toHaveTextContent("Exposure remains"));
    expect(screen.getByTestId("emergency-state")).not.toHaveTextContent("HALTED");
  });

  it("reports 'Emergency exit incomplete' once exposure is flat but the exit is unfinished", async () => {
    server.use(emergency({ state: "EMERGENCY_EXIT_INCOMPLETE", remaining_exposure: "0" }));
    render(wrap(<KillSwitch agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("emergency-state")).toHaveTextContent("Emergency exit incomplete"));
    // Still visible: the emergency exit is not finished even though exposure is 0.
    expect(screen.getByTestId("kill-switch").dataset.visible).toBe("true");
  });
});
