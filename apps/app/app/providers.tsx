"use client";
import React from "react";
import { LiveProvider, type Environment } from "@/lib/live/provider";

/** Client boundary that supplies the live-API + query providers to the static
 * app-router tree. Environment defaults to testnet (mainnet stays gated by the
 * backend readiness response, never by a frontend flag). */
export function Providers({ children }: { children: React.ReactNode }) {
  const environment: Environment =
    (process.env.NEXT_PUBLIC_ENVIRONMENT as Environment) === "mainnet" ? "mainnet" : "testnet";
  return <LiveProvider environment={environment}>{children}</LiveProvider>;
}
