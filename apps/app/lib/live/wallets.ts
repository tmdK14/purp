"use client";
/**
 * Multiple-wallet identity UI hooks (Plan 5). Uses the backend `/auth/wallets`
 * workflow: list, request add-wallet challenge, verify a FRESH signature from
 * the new wallet, remove a secondary wallet. Authentication-wallet state is kept
 * separate from the wallet/network used for a Robinhood Chain deposit.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "../purp";

export interface WalletBinding {
  wallet_address: string;
  is_primary: boolean;
  verified_at: string | null;
}
export interface WalletList {
  wallets: WalletBinding[];
}

const KEY = ["auth", "wallets"] as const;

export const useWallets = () =>
  useQuery<WalletList>({ queryKey: KEY, queryFn: () => purp.get<WalletList>("/auth/wallets") });

/** Request an add-wallet challenge for a NEW wallet (session-authenticated). */
export async function requestAddWalletChallenge(address: string) {
  return purp.post<{ nonce: string; message: string; expires_at: string }>(
    "/auth/wallets/nonce",
    { body: { address } }
  );
}

/** Verify the new wallet's fresh signature and attach it. */
export function useVerifyAddWallet() {
  const qc = useQueryClient();
  return useMutation<WalletList, unknown, { address: string; nonce: string; signature: string }>({
    mutationFn: (b) => purp.post<WalletList>("/auth/wallets/verify", { body: b }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

/** Remove an eligible secondary wallet (never the last active / the primary). */
export function useRemoveWallet() {
  const qc = useQueryClient();
  return useMutation<WalletList, unknown, { address: string }>({
    mutationFn: (b) => purp.post<WalletList>("/auth/wallets/remove", { body: b, idempotencyKey: newIdempotencyKey() }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}
