"use client";

import { Loader2, Wallet } from "lucide-react";

import { shortAddress, useWallet } from "@/lib/wallet";

/** Launchpad-native sign-in.
 *
 * Agents are owned by the wallet that creates them, so sign-in is a
 * prerequisite rather than an afterthought — and it has to be reachable from
 * wherever that requirement first bites. Previously the only sign-in lived on
 * the Execution page, which is hidden from navigation, so a new user was told to
 * go somewhere they could not find.
 */
function ConnectWallet({
  compact = false,
  reason = "",
}: {
  compact?: boolean;
  reason?: string;
}) {
  const { token, address, ready, busy, error, connect, disconnect } = useWallet();

  if (!ready) {
    return <span className="text-xs text-muted">…</span>;
  }

  if (token) {
    return (
      <div className="flex items-center gap-2">
        <span className="rounded-md border border-edge bg-panel px-2 py-1 font-mono text-[11px] text-muted">
          {shortAddress(address)}
        </span>
        <button
          type="button"
          onClick={disconnect}
          className="text-[11px] text-muted transition-colors hover:text-ink"
        >
          Disconnect
        </button>
      </div>
    );
  }

  return (
    <div className={compact ? "" : "space-y-2"}>
      <button
        type="button"
        onClick={connect}
        disabled={busy}
        className="inline-flex items-center gap-2 rounded-md border border-accent/50 bg-accent/10 px-3 py-1.5 text-sm text-ink transition-colors hover:bg-accent/20 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {busy ? <Loader2 className="size-3.5 animate-spin" /> : <Wallet className="size-3.5" />}
        {busy ? "Check your wallet…" : "Connect wallet"}
      </button>
      {!compact && reason && <p className="text-xs text-muted">{reason}</p>}
      {error && <p className="text-xs text-rose-400">{error}</p>}
    </div>
  );
}

export { ConnectWallet };
