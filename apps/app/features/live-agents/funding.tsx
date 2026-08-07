"use client";
import React, { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { PurpApiError, purp, newIdempotencyKey } from "@/lib/purp";
import type { Schemas } from "@/lib/purp";
import { useLive } from "@/lib/live/provider";

type FundingIntent = Schemas["LiveFundingIntentOut"];
type DepositStatus = Schemas["LiveDepositStatusOut"];

const DEPOSIT_STATES: Record<string, string> = {
  CREATED: "Awaiting wallet",
  AWAITING_WALLET: "Awaiting wallet",
  USER_SIGNED: "Wallet signed",
  SUBMITTED: "Submitted",
  CHAIN_CONFIRMED: "Chain confirmed",
  LIGHTER_PENDING: "Lighter credit pending",
  SETTLED: "Settled",
  FAILED: "Failed",
  EXPIRED: "Expired",
  REORGED: "Reorg detected",
  MANUAL_REVIEW: "Manual review",
};

/**
 * USDG funding. Funding is UNAVAILABLE while the verified contract registry (or
 * the unresolved testnet-deposit boundary) blocks intent creation — the backend
 * returns CONTRACT_REGISTRY_UNVERIFIED and this UI keeps the action disabled. The
 * browser never builds calldata: it renders and submits ONLY the backend-generated
 * verified transaction, and requires exact agreement before wallet submission.
 * "Funded" is shown only at SETTLED (Lighter credit + clean reconciliation) —
 * never after chain confirmation alone.
 */
export function Funding({ agentId, connectedWallet, connectedChainId }: {
  agentId: number;
  connectedWallet?: string;
  connectedChainId?: number;
}) {
  const { environment, hasSession } = useLive();
  const [amount, setAmount] = useState("");
  const [wallet, setWallet] = useState("");
  const [intent, setIntent] = useState<FundingIntent | null>(null);
  const [unavailable, setUnavailable] = useState<string | null>(null);
  const [agreed, setAgreed] = useState(false);

  // Base units are exact integers. Never coerce through JS Number where a large
  // value (18-dp tokens, or 6-dp above ~9e9) would silently round — reject any
  // amount that would lose precision instead of corrupting the money path.
  const amountRaw = amount.trim();
  const amountValid =
    /^[0-9]+$/.test(amountRaw) &&
    amountRaw !== "0" &&
    Number.isSafeInteger(Number(amountRaw)) &&
    String(Number(amountRaw)) === amountRaw;

  const create = useMutation({
    mutationFn: () =>
      purp.post<FundingIntent>(`/v1/live/agents/${agentId}/funding/intents`, {
        body: { amount_base_units: Number(amountRaw), intent_nonce: newIdempotencyKey(), user_wallet: wallet },
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: (i) => { setIntent(i); setUnavailable(null); setAgreed(false); },
    onError: (e) => {
      if (e instanceof PurpApiError && e.code === "CONTRACT_REGISTRY_UNVERIFIED") {
        setUnavailable("Funding is unavailable — the verified contract registry / testnet-deposit boundary is unresolved.");
      } else {
        setUnavailable(e instanceof PurpApiError ? e.message : "Funding request failed.");
      }
    },
  });

  const status = useQuery<DepositStatus>({
    queryKey: ["live", "agents", agentId, "deposit", intent?.intent_id],
    queryFn: () => purp.get<DepositStatus>(`/v1/live/agents/${agentId}/funding/intents/${intent!.intent_id}`),
    enabled: hasSession && !!intent,
    refetchInterval: 5000,
  });

  // Local pre-submission verification: the connected wallet + chain must EXACTLY
  // match the intent (the wallet field IS the intent's user_wallet) before the
  // wallet is asked to sign. FAIL CLOSED: if the connected wallet/chain are not
  // known (no connector wired), treat that as a mismatch — never as "no mismatch".
  const connectionKnown = !!connectedWallet && connectedChainId !== undefined;
  const walletMismatch =
    !!intent && (!connectionKnown || wallet.toLowerCase() !== (connectedWallet ?? "").toLowerCase());
  const chainMismatch = !!intent && (!connectionKnown || connectedChainId !== intent.chain_id);

  return (
    <section data-testid="funding" aria-label="USDG funding">
      <div className="flex gap-2">
        <input aria-label="Amount (base units)" value={amount} onChange={(e) => setAmount(e.target.value)} className="w-40 rounded border px-2 py-1 text-xs" />
        <input aria-label="Your wallet" value={wallet} onChange={(e) => setWallet(e.target.value)} className="flex-1 rounded border px-2 py-1 text-xs" />
        <button type="button" data-testid="create-funding" disabled={create.isPending || !amountValid || !wallet.trim()} onClick={() => create.mutate()} className="rounded bg-black px-2 py-1 text-xs text-white disabled:opacity-50">
          Create deposit intent
        </button>
      </div>
      {amountRaw !== "" && !amountValid && (
        <p data-testid="amount-invalid" className="mt-1 text-[11px] text-red-600">
          Enter the exact whole number of base units (no decimals); amounts that would lose precision are rejected.
        </p>
      )}

      {unavailable && (
        <p data-testid="funding-unavailable" className="mt-2 rounded bg-amber-500/15 px-2 py-1 text-xs text-amber-700">
          {unavailable}
        </p>
      )}

      {intent && (
        <div data-testid="tx-summary" className="mt-2 rounded border p-2 text-[11px]">
          <div className="font-semibold">Verify this backend-generated transaction before signing</div>
          <dl className="mt-1 grid grid-cols-2 gap-x-3">
            <dt className="text-muted">Environment</dt><dd data-testid="sum-env">{intent.environment}</dd>
            <dt className="text-muted">Chain</dt><dd data-testid="sum-chain">{intent.chain_id}</dd>
            <dt className="text-muted">Token</dt><dd data-testid="sum-token">{intent.token_address} ({intent.token_decimals} dp)</dd>
            <dt className="text-muted">Amount</dt><dd data-testid="sum-amount">{intent.amount} ({intent.amount_base_units} base)</dd>
            <dt className="text-muted">Spender</dt><dd>{intent.spender}</dd>
            <dt className="text-muted">Destination</dt><dd data-testid="sum-dest">{intent.destination_contract}</dd>
            <dt className="text-muted">Subaccount</dt><dd>{intent.recipient_account_index}</dd>
            <dt className="text-muted">Registry version</dt><dd>{intent.registry_version}</dd>
            <dt className="text-muted">Expires</dt><dd>{new Date(intent.expires_at).toISOString()}</dd>
          </dl>
          {(walletMismatch || chainMismatch) && (
            <p data-testid="mismatch" className="mt-1 text-red-600">
              {!connectionKnown
                ? "Connect your funding wallet so the network and address can be verified before signing."
                : `${chainMismatch ? "Wrong network — switch to the required chain. " : ""}${walletMismatch ? "Connected wallet does not match the intent." : ""}`}
            </p>
          )}
          <label className="mt-1 flex items-center gap-2">
            <input type="checkbox" data-testid="agree" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
            I have verified these exact details match.
          </label>
          <button
            type="button"
            data-testid="submit-deposit"
            disabled={!agreed || !!walletMismatch || !!chainMismatch}
            className="mt-1 rounded bg-green-600 px-2 py-1 text-white disabled:opacity-50"
          >
            Sign in wallet
          </button>
          <p className="mt-1 text-muted">Calls are backend-generated (approve + deposit); the browser never builds calldata.</p>
        </div>
      )}

      {intent && status.data && (
        <div data-testid="deposit-status" className="mt-2 text-xs">
          Deposit: <span data-testid="deposit-state">{DEPOSIT_STATES[status.data.state] ?? status.data.state}</span>
          {/* "Funded" only at SETTLED — never after chain confirmation alone. */}
          <span data-testid="funded" className="ml-2">
            {status.data.settled ? "✓ Funded (Lighter credit + clean reconciliation)" : "Not funded yet"}
          </span>
        </div>
      )}
    </section>
  );
}
