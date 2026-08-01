import { describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { server } from "./msw/server";
import { LiveProvider } from "../lib/live/provider";
import { EmailVerification } from "../features/live-agents/email-verification";
import { PushSubscriptions } from "../features/live-agents/push";
import { NotificationCenter } from "../features/live-agents/notification-center";
import { WalletManager } from "../features/wallets/wallet-manager";

const BASE = "http://localhost:8000";
const wrap = (ui: React.ReactNode) => <LiveProvider environment="mainnet">{ui}</LiveProvider>;

describe("EmailVerification", () => {
  it("shows a replayed/expired token error from the typed API error", async () => {
    server.use(
      http.get(`${BASE}/v1/live/email-readiness`, () => HttpResponse.json({ verified: false })),
      http.post(`${BASE}/v1/live/email-verification/confirm`, () =>
        HttpResponse.json({ error: { code: "VALIDATION_ERROR", message: "token replayed" } }, { status: 422 })
      )
    );
    render(wrap(<EmailVerification />));
    await waitFor(() => screen.getByTestId("email-verified"));
    await userEvent.type(screen.getByLabelText("Verification token"), "tok");
    await userEvent.click(screen.getByTestId("confirm-email"));
    await waitFor(() => expect(screen.getByTestId("email-error")).toHaveTextContent(/VALIDATION_ERROR|replayed/i));
  });
});

describe("PushSubscriptions", () => {
  it("registers, tests, and reflects readiness + tested device count", async () => {
    (globalThis as any).Notification = { permission: "granted" };
    let ready = false;
    server.use(
      http.get(`${BASE}/v1/live/push-subscriptions`, () =>
        HttpResponse.json({ ready, tested_device_count: ready ? 1 : 0 })
      ),
      http.post(`${BASE}/v1/live/push-subscriptions`, () => HttpResponse.json({ ok: true, operation_reference: "push:1" }, { status: 201 })),
      http.post(`${BASE}/v1/live/push-subscriptions/test`, () => { ready = true; return HttpResponse.json({ ok: true, operation_reference: "push_test:1" }); })
    );
    render(wrap(<PushSubscriptions />));
    await waitFor(() => expect(screen.getByTestId("push-ready")).toHaveTextContent("Ready: no"));
    await userEvent.type(screen.getByLabelText("Device endpoint"), "dev-1");
    await userEvent.click(screen.getByTestId("register-push"));
    await userEvent.click(screen.getByTestId("test-push"));
    await waitFor(() => expect(screen.getByTestId("tested-count")).toHaveTextContent("1"));
  });
});

describe("NotificationCenter", () => {
  it("shows deduplicated material events with unread state and does not imply emergency stopped", async () => {
    server.use(
      http.get(`${BASE}/v1/live/notifications`, () =>
        HttpResponse.json({ notifications: [
          { id: 1, incident_id: "inc1", event_type: "emergency_exit_incomplete", material_state_version: 2, channel: "push", final_status: "FAILED", unread: true, created_at: "t" },
        ] })
      )
    );
    render(wrap(<NotificationCenter />));
    await waitFor(() => expect(screen.getAllByTestId("notification")).toHaveLength(1));
    expect(screen.getByTestId("unread-count")).toHaveTextContent("1");
    // A FAILED delivery must not read as "emergency stopped".
    expect(screen.getByTestId("notification-center")).toHaveTextContent(/does not stop emergency/i);
  });
});

describe("WalletManager", () => {
  function walletApi(wallets: any[]) {
    server.use(http.get(`${BASE}/auth/wallets`, () => HttpResponse.json({ wallets })));
  }

  it("labels primary, blocks removing the last wallet", async () => {
    walletApi([{ wallet_address: "0xprimary", is_primary: true, verified_at: "t" }]);
    render(wrap(<WalletManager />));
    await waitFor(() => expect(screen.getByTestId("primary-badge")).toBeInTheDocument());
    expect(screen.getByTestId("last-wallet-note")).toBeInTheDocument();
    expect(screen.getByTestId("remove-0xprimary")).toBeDisabled();
  });

  it("add-wallet: challenge -> fresh signature -> verify attaches", async () => {
    walletApi([{ wallet_address: "0xprimary", is_primary: true, verified_at: "t" }]);
    (globalThis as any).ethereum = { request: vi.fn().mockResolvedValue("0xsignature") };
    let verified: any = null;
    server.use(
      http.post(`${BASE}/auth/wallets/nonce`, () => HttpResponse.json({ nonce: "n1", message: "sign me", expires_at: "t" })),
      http.post(`${BASE}/auth/wallets/verify`, async ({ request }) => {
        verified = await request.json();
        return HttpResponse.json({ wallets: [
          { wallet_address: "0xprimary", is_primary: true, verified_at: "t" },
          { wallet_address: "0xnew", is_primary: false, verified_at: "t" },
        ] });
      })
    );
    render(wrap(<WalletManager />));
    await waitFor(() => screen.getByTestId("add-wallet"));
    await userEvent.type(screen.getByLabelText("New wallet address"), "0xnew");
    await userEvent.click(screen.getByTestId("add-wallet"));
    await waitFor(() => expect(verified).toEqual({ address: "0xnew", nonce: "n1", signature: "0xsignature" }));
  });

  it("surfaces a wallet-already-owned conflict as a typed message", async () => {
    walletApi([{ wallet_address: "0xprimary", is_primary: true, verified_at: "t" }]);
    (globalThis as any).ethereum = { request: vi.fn().mockResolvedValue("0xsig") };
    server.use(
      http.post(`${BASE}/auth/wallets/nonce`, () => HttpResponse.json({ nonce: "n", message: "m", expires_at: "t" })),
      http.post(`${BASE}/auth/wallets/verify`, () =>
        HttpResponse.json({ error: { code: "WALLET_MISMATCH", message: "already bound" } }, { status: 409 })
      )
    );
    render(wrap(<WalletManager />));
    await waitFor(() => screen.getByTestId("add-wallet"));
    await userEvent.type(screen.getByLabelText("New wallet address"), "0xtaken");
    await userEvent.click(screen.getByTestId("add-wallet"));
    await waitFor(() => expect(screen.getByTestId("add-wallet-conflict")).toHaveTextContent(/already bound to another user/i));
  });
});
