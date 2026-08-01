"use client";
import React, { useState } from "react";
import { PurpApiError } from "@/lib/purp";
import {
  requestAddWalletChallenge,
  useRemoveWallet,
  useVerifyAddWallet,
  useWallets,
} from "@/lib/live/wallets";

/**
 * Multiple-wallet management. One user may hold several verified wallets; the
 * primary is labeled and never changes automatically. Adding a wallet requires a
 * FRESH signature from the new wallet (the add-wallet challenge is signed by that
 * wallet). The last active wallet cannot be removed. A wallet already bound to
 * another user surfaces a typed conflict. The AUTHENTICATION wallet is distinct
 * from the wallet/network used for a Robinhood Chain deposit.
 */
export function WalletManager() {
  const wallets = useWallets();
  const verify = useVerifyAddWallet();
  const remove = useRemoveWallet();
  const [newAddr, setNewAddr] = useState("");
  const [conflict, setConflict] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const list = wallets.data?.wallets ?? [];
  const canRemove = list.length > 1;

  async function addWallet() {
    setConflict(null);
    setBusy(true);
    try {
      const challenge = await requestAddWalletChallenge(newAddr);
      const eth = (globalThis as any).ethereum;
      if (!eth) throw new Error("No wallet available to sign");
      // The NEW wallet signs the add-wallet challenge (fresh signature).
      const signature: string = await eth.request({
        method: "personal_sign",
        params: [challenge.message, newAddr],
      });
      await verify.mutateAsync({ address: newAddr, nonce: challenge.nonce, signature });
      setNewAddr("");
    } catch (e) {
      if (e instanceof PurpApiError && e.code === "WALLET_MISMATCH") {
        setConflict("That wallet is already bound to another user.");
      } else if (e instanceof PurpApiError) {
        setConflict(e.message);
      } else {
        setConflict((e as Error).message);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <section data-testid="wallet-manager" aria-label="Wallet management">
      <p className="text-[11px] text-muted/70">
        Your authentication wallet is separate from the wallet and network you use for a Robinhood Chain deposit.
      </p>
      <ul className="mt-2 space-y-1">
        {list.map((w) => (
          <li key={w.wallet_address} data-testid="wallet-row" className="flex items-center justify-between text-xs">
            <span>
              {w.wallet_address}
              {w.is_primary && (
                <span data-testid="primary-badge" className="ml-2 rounded bg-black/10 px-1 text-[10px]">
                  Primary
                </span>
              )}
            </span>
            <button
              type="button"
              data-testid={`remove-${w.wallet_address}`}
              disabled={!canRemove || w.is_primary}
              onClick={() => remove.mutate({ address: w.wallet_address })}
              className="rounded border px-2 py-0.5 disabled:opacity-40"
              title={!canRemove ? "Cannot remove the last active wallet" : w.is_primary ? "Set a new primary first" : "Remove"}
            >
              Remove
            </button>
          </li>
        ))}
      </ul>
      {!canRemove && (
        <p data-testid="last-wallet-note" className="mt-1 text-[11px] text-amber-700">
          The last active wallet cannot be removed without a separately approved recovery mechanism.
        </p>
      )}
      <div className="mt-2 flex gap-2">
        <input aria-label="New wallet address" value={newAddr} onChange={(e) => setNewAddr(e.target.value)} className="flex-1 rounded border px-2 py-1 text-xs" />
        <button type="button" data-testid="add-wallet" disabled={busy || !newAddr} onClick={addWallet} className="rounded bg-black px-2 py-1 text-xs text-white disabled:opacity-50">
          {busy ? "Adding…" : "Add wallet"}
        </button>
      </div>
      {conflict && (
        <p data-testid="add-wallet-conflict" className="mt-1 text-[11px] text-red-600">
          {conflict}
        </p>
      )}
    </section>
  );
}
