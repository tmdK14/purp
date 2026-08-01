import { describe, expect, it } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { Funding } from "../features/live-agents/funding";
import { EmergencyGatewayLink } from "../features/live-agents/emergency-gateway-link";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="testnet">{ui}</LiveProvider>;

describe("Funding", () => {
  it("stays unavailable when the contract registry is unverified", async () => {
    server.use(
      http.post(`${BASE}/v1/live/agents/1/funding/intents`, () =>
        HttpResponse.json({ error: { code: "CONTRACT_REGISTRY_UNVERIFIED", message: "no verified entry" } }, { status: 409 })
      )
    );
    render(wrap(<Funding agentId={1} />));
    await userEvent.type(screen.getByLabelText("Amount (base units)"), "20000000");
    await userEvent.type(screen.getByLabelText("Your wallet"), "0xowner");
    await userEvent.click(screen.getByTestId("create-funding"));
    await waitFor(() => expect(screen.getByTestId("funding-unavailable")).toHaveTextContent(/unresolved/i));
    expect(screen.queryByTestId("tx-summary")).toBeNull();
  });

  const INTENT = {
    intent_id: 5, environment: "testnet", chain_id: 123456, token_address: "0xUSDG",
    token_decimals: 6, amount_base_units: 20000000, amount: "20", spender: "0xZK",
    destination_contract: "0xZK", recipient_account_index: 2, registry_version: 1,
    expires_at: "2026-08-02T01:00:00Z", state: "CREATED",
    calls: [{ kind: "approve", to: "0xUSDG", selector: "0x095ea7b3", calldata: "0xabc" }],
  };

  it("renders the backend transaction summary and blocks submit on wrong chain", async () => {
    server.use(
      http.post(`${BASE}/v1/live/agents/1/funding/intents`, () => HttpResponse.json(INTENT, { status: 201 })),
      http.get(`${BASE}/v1/live/agents/1/funding/intents/5`, () =>
        HttpResponse.json({ intent_id: 5, state: "CHAIN_CONFIRMED", tx_hash: "0xtx", settled: false, unmet_condition: "LIGHTER_COLLATERAL_CREDITED" })
      )
    );
    // Connected to the WRONG chain.
    render(wrap(<Funding agentId={1} connectedWallet="0xowner" connectedChainId={1} />));
    await userEvent.type(screen.getByLabelText("Amount (base units)"), "20000000");
    await userEvent.type(screen.getByLabelText("Your wallet"), "0xowner");
    await userEvent.click(screen.getByTestId("create-funding"));
    await waitFor(() => expect(screen.getByTestId("tx-summary")).toBeInTheDocument());
    expect(screen.getByTestId("sum-chain")).toHaveTextContent("123456");
    expect(screen.getByTestId("sum-amount")).toHaveTextContent("20");
    await userEvent.click(screen.getByTestId("agree"));
    expect(screen.getByTestId("mismatch")).toHaveTextContent(/wrong network/i);
    expect(screen.getByTestId("submit-deposit")).toBeDisabled(); // wrong chain blocks submit
  });

  it("never shows funded after chain confirmation alone (only at SETTLED)", async () => {
    server.use(
      http.post(`${BASE}/v1/live/agents/1/funding/intents`, () => HttpResponse.json(INTENT, { status: 201 })),
      http.get(`${BASE}/v1/live/agents/1/funding/intents/5`, () =>
        HttpResponse.json({ intent_id: 5, state: "CHAIN_CONFIRMED", tx_hash: "0xtx", settled: false, unmet_condition: "LIGHTER_COLLATERAL_CREDITED" })
      )
    );
    render(wrap(<Funding agentId={1} connectedWallet="0xowner" connectedChainId={123456} />));
    await userEvent.type(screen.getByLabelText("Amount (base units)"), "20000000");
    await userEvent.type(screen.getByLabelText("Your wallet"), "0xowner");
    await userEvent.click(screen.getByTestId("create-funding"));
    await waitFor(() => expect(screen.getByTestId("deposit-state")).toHaveTextContent("Chain confirmed"));
    expect(screen.getByTestId("funded")).toHaveTextContent("Not funded yet");
  });
});

describe("EmergencyGatewayLink", () => {
  it("links to the independent gateway domain and does not proxy privileged ops", () => {
    render(<EmergencyGatewayLink gatewayUrl="https://emergency.example" />);
    const link = screen.getByTestId("gateway-link");
    expect(link).toHaveAttribute("href", "https://emergency.example");
    expect(link).toHaveAttribute("target", "_blank");
    expect(screen.getByTestId("emergency-gateway-link")).toHaveTextContent(/does not proxy/i);
  });
});
