import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { KillSwitch } from "../features/live-agents/kill-switch";
import { ReadinessPanel } from "../features/live-agents/readiness-panel";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="testnet">{ui}</LiveProvider>;

describe("KillSwitch — exposure under a HALTED label", () => {
  it("stays visible and warns about remaining exposure even when state is HALTED", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/emergency-status`, () =>
        HttpResponse.json({
          state: "HALTED", // lifecycle says halted...
          remaining_exposure: "742.10", // ...but exposure is NOT flat
          signer_available: true, venue_available: true, stale_pricing: false,
          next_retry_at: null, current_emergency_slippage_bps: null, max_approved_slippage_bps: null,
        })
      )
    );
    render(wrap(<KillSwitch agentId={1} />));
    // The kill switch is NOT hidden by the HALTED label.
    await waitFor(() => expect(screen.getByTestId("kill-switch")).toHaveAttribute("data-visible", "true"));
    // A remaining-exposure warning is shown, and the raw value is present.
    expect(screen.getByTestId("exposure-warning")).toHaveTextContent(/open exposure remains/i);
    expect(screen.getByTestId("remaining-exposure")).toHaveTextContent("742.10");
    // The status chip must NOT read "HALTED" while exposure remains.
    expect(screen.getByTestId("emergency-state")).not.toHaveTextContent(/HALTED/i);
    expect(screen.getByTestId("emergency-state")).toHaveTextContent(/exposure remains/i);
    // The halt control remains available.
    expect(screen.getByTestId("halt-button")).toBeInTheDocument();
  });

  it("stays visible for an UNKNOWN state even with zero reported exposure", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/emergency-status`, () =>
        HttpResponse.json({
          state: "UNKNOWN", // unmapped/unresolved — never treated as 'resolved'
          remaining_exposure: "0", signer_available: true, venue_available: true,
          stale_pricing: false, next_retry_at: null,
          current_emergency_slippage_bps: null, max_approved_slippage_bps: null,
        })
      )
    );
    render(wrap(<KillSwitch agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("kill-switch")).toHaveAttribute("data-visible", "true"));
  });

  it("is dormant only for a resolved/idle state with no exposure", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/emergency-status`, () =>
        HttpResponse.json({
          state: "IDLE", remaining_exposure: "0", signer_available: true, venue_available: true,
          stale_pricing: false, next_retry_at: null,
          current_emergency_slippage_bps: null, max_approved_slippage_bps: null,
        })
      )
    );
    render(wrap(<KillSwitch agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("kill-switch")).toHaveAttribute("data-visible", "false"));
  });
});

describe("ReadinessPanel — renders backend statuses exactly", () => {
  const STATUSES = ["SATISFIED", "BLOCKED", "PENDING", "STALE", "UNAVAILABLE", "NOT_APPLICABLE"] as const;
  const LABELS: Record<string, RegExp> = {
    SATISFIED: /Satisfied/, BLOCKED: /^Blocked$/, PENDING: /Pending/,
    STALE: /Stale/, UNAVAILABLE: /Unavailable/, NOT_APPLICABLE: /N\/A/,
  };

  it("shows each of the six status values and marks BLOCKED_REQUIRED distinctly", async () => {
    server.use(
      http.get(`${BASE}/v1/live/agents/1/readiness`, () =>
        HttpResponse.json({
          lifecycle_state: "PROVISIONED", readiness_state: "BLOCKED",
          display_state: "MAINNET_BLOCKED", environment: "testnet", snapshot_version: "s1",
          blockers: STATUSES.map((s, i) => ({
            code: `GATE_${s}`, status: s,
            blocked_required: s === "BLOCKED", // one hard external gate
            user_action_available: i % 2 === 0,
          })),
        })
      )
    );
    render(wrap(<ReadinessPanel agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("readiness-panel")).toBeInTheDocument());
    expect(screen.getAllByTestId("blocker")).toHaveLength(6);
    // Every backend status value is rendered with its exact label.
    const labels = screen.getAllByTestId("blocker-status").map((n) => n.textContent ?? "");
    for (const s of STATUSES) {
      expect(labels.some((t) => LABELS[s].test(t))).toBe(true);
    }
    // BLOCKED_REQUIRED is visually distinct (its own badge), shown exactly once.
    expect(screen.getAllByTestId("blocked-required")).toHaveLength(1);
  });
});
