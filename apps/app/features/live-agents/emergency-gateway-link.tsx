"use client";
import React from "react";

/**
 * The independent emergency gateway is a SEPARATE application on its own domain.
 * The main app only LINKS to it — it never proxies or reproduces the gateway's
 * privileged operations (halt / credential revocation / incident status /
 * remaining exposure). The gateway works without the main application.
 */
export function EmergencyGatewayLink({
  gatewayUrl = process.env.NEXT_PUBLIC_EMERGENCY_GATEWAY_URL ?? "https://emergency.purp.win",
}: {
  gatewayUrl?: string;
}) {
  return (
    <section data-testid="emergency-gateway-link" aria-label="Independent emergency gateway">
      <p className="text-xs">
        If this app is unavailable, use the <strong>independent emergency gateway</strong> — a separate
        service on its own domain that works without this application.
      </p>
      <a
        data-testid="gateway-link"
        href={gatewayUrl}
        target="_blank"
        rel="noopener noreferrer"
        className="mt-1 inline-block rounded bg-red-600 px-3 py-1 text-xs font-semibold text-white"
      >
        Open emergency gateway ↗
      </a>
      <p className="mt-1 text-[11px] text-muted/70">
        The gateway exposes only authenticated halt, credential revocation, incident status, and
        remaining exposure. This app does not proxy those privileged operations.
      </p>
    </section>
  );
}
