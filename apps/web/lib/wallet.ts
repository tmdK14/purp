"use client";

import { useCallback, useEffect, useState } from "react";

import { api } from "@/lib/api";

declare global {
  interface Window {
    ethereum?: { request(args: { method: string; params?: unknown[] }): Promise<unknown> };
  }
}

/** Wallet session shared across the app.
 *
 * Previously the sign-in flow lived inline in the Execution page, which is
 * hidden from navigation. A Launchpad user who hit "connect a wallet" was told
 * to go somewhere they could not find and the message did not even link there —
 * so the funnel ended at a dead end. Extracting it here lets any surface offer
 * sign-in without duplicating the challenge/signature dance.
 *
 * The token lives in localStorage under the same keys the Execution page has
 * always used, so an existing session keeps working and signing in from either
 * surface is signing in to both.
 *
 * Cross-tab and cross-component updates go through a custom event: two mounted
 * consumers must not disagree about whether the user is signed in.
 */

const TOKEN_KEY = "purp_session";
const ADDRESS_KEY = "purp_address";
const CHANGED = "purp:session-changed";

function read() {
  if (typeof window === "undefined") return { token: "", address: "" };
  return {
    token: localStorage.getItem(TOKEN_KEY) || "",
    address: localStorage.getItem(ADDRESS_KEY) || "",
  };
}

function broadcast() {
  window.dispatchEvent(new Event(CHANGED));
}

export function useWallet() {
  const [token, setToken] = useState("");
  const [address, setAddress] = useState("");
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const sync = useCallback(() => {
    const current = read();
    setToken(current.token);
    setAddress(current.address);
  }, []);

  useEffect(() => {
    sync();
    setReady(true);
    window.addEventListener(CHANGED, sync);
    // `storage` only fires in *other* tabs, which is exactly what the custom
    // event does not cover.
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(CHANGED, sync);
      window.removeEventListener("storage", sync);
    };
  }, [sync]);

  const connect = useCallback(async () => {
    if (typeof window === "undefined" || !window.ethereum) {
      setError("Install an EVM wallet to sign in.");
      return false;
    }
    setBusy(true);
    setError("");
    try {
      const accounts = (await window.ethereum.request({
        method: "eth_requestAccounts",
      })) as string[];
      const wallet = accounts[0];
      const challenge = await api.authNonce(wallet);

      // Wallets disagree on personal_sign argument order; try both rather than
      // failing sign-in on a wallet that is merely idiosyncratic.
      let signature: string;
      try {
        signature = (await window.ethereum.request({
          method: "personal_sign",
          params: [challenge.message, wallet],
        })) as string;
      } catch {
        signature = (await window.ethereum.request({
          method: "personal_sign",
          params: [wallet, challenge.message],
        })) as string;
      }

      const session = await api.authVerify(wallet, challenge.nonce, signature);
      localStorage.setItem(TOKEN_KEY, session.token);
      localStorage.setItem(ADDRESS_KEY, session.address);
      broadcast();
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Wallet sign-in failed.");
      return false;
    } finally {
      setBusy(false);
    }
  }, []);

  const disconnect = useCallback(() => {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(ADDRESS_KEY);
    broadcast();
  }, []);

  return { token, address, ready, busy, error, connect, disconnect };
}

/** Shorten an address for display without losing its identifying ends. */
export function shortAddress(address: string): string {
  return address.length > 10 ? `${address.slice(0, 6)}…${address.slice(-4)}` : address;
}
