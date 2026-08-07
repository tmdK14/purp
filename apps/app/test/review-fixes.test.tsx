import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { Funding } from "../features/live-agents/funding";
import { KillSwitch } from "../features/live-agents/kill-switch";
import { useHalt } from "../lib/live/hooks";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode, onSessionExpired?: () => void) => (
  <LiveProvider environment="testnet" onSessionExpired={onSessionExpired}>{ui}</LiveProvider>
);

const INTENT = {
  intent_id: 5, environment: "testnet", chain_id: 123456, token_address: "0xUSDG",
  token_decimals: 6, amount_base_units: 20000000, amount: "20", spender: "0xZK",
  destination_contract: "0xZK", recipient_account_index: 2, registry_version: 1,
  expires_at: "2026-08-02T01:00:00Z", state: "CREATED", calls: [],
};

describe("H1 — funding fails closed when the connected wallet/chain is unknown", () => {
  it("blocks signing and asks the user to connect a wallet (never treats unknown as a match)", async () => {
    server.use(http.post(`${BASE}/v1/live/agents/1/funding/intents`, () => HttpResponse.json(INTENT, { status: 201 })));
    // No connectedWallet / connectedChainId props → connection unknown.
    render(wrap(<Funding agentId={1} />));
    await userEvent.type(screen.getByLabelText("Amount (base units)"), "20000000");
    await userEvent.type(screen.getByLabelText("Your wallet"), "0xowner");
    await userEvent.click(screen.getByTestId("create-funding"));
    await waitFor(() => expect(screen.getByTestId("tx-summary")).toBeInTheDocument());
    await userEvent.click(screen.getByTestId("agree"));
    expect(screen.getByTestId("mismatch")).toHaveTextContent(/connect your funding wallet/i);
    expect(screen.getByTestId("submit-deposit")).toBeDisabled();
  });
});

describe("M3 — funding rejects amounts that would lose precision", () => {
  it("disables intent creation for a non-integer / unsafe amount and explains why", async () => {
    render(wrap(<Funding agentId={1} />));
    await userEvent.type(screen.getByLabelText("Your wallet"), "0xowner");
    await userEvent.type(screen.getByLabelText("Amount (base units)"), "20000000.5");
    expect(screen.getByTestId("amount-invalid")).toBeInTheDocument();
    expect(screen.getByTestId("create-funding")).toBeDisabled();
    // A value beyond Number.MAX_SAFE_INTEGER is also rejected.
    await userEvent.clear(screen.getByLabelText("Amount (base units)"));
    await userEvent.type(screen.getByLabelText("Amount (base units)"), "9007199254740993");
    expect(screen.getByTestId("create-funding")).toBeDisabled();
  });
});

describe("M2 — a 401 on a command triggers session expiry (never swallowed)", () => {
  function HaltProbe() {
    const halt = useHalt(1);
    return <button data-testid="do-halt" onClick={() => halt.mutate({ reason: "x" })}>halt</button>;
  }
  it("calls onSessionExpired when a mutation returns 401", async () => {
    const onExpire = vi.fn();
    server.use(http.post(`${BASE}/v1/live/agents/1/halt`, () =>
      HttpResponse.json({ error: { code: "UNAUTHENTICATED", message: "expired" } }, { status: 401 })));
    render(wrap(<HaltProbe />, onExpire));
    await userEvent.click(screen.getByTestId("do-halt"));
    await waitFor(() => expect(onExpire).toHaveBeenCalled());
  });
});

describe("L5 — kill-switch stays visible while pricing is stale (UNKNOWN reconciliation)", () => {
  it("marks data-visible true with zero exposure but stale pricing", async () => {
    server.use(http.get(`${BASE}/v1/live/agents/1/emergency-status`, () =>
      HttpResponse.json({ state: "IDLE", remaining_exposure: "0", signer_available: true,
        venue_available: true, stale_pricing: true, next_retry_at: null,
        current_emergency_slippage_bps: null, max_approved_slippage_bps: null })));
    render(wrap(<KillSwitch agentId={1} />));
    await waitFor(() => expect(screen.getByTestId("kill-switch")).toHaveAttribute("data-visible", "true"));
  });
});
