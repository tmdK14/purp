"use client";
import React from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "@/lib/purp";
import { useRevocationStatus, useRequestRevocation } from "@/lib/live/hooks";

const LIFECYCLE = [
  "Policy disabling",
  "New signatures blocked",
  "Open orders cancelling",
  "Reconciliation",
  "Bounded flattening (only on confirmed exposure)",
  "Venue credential replacement/revocation",
  "Pending user L1 authorization (where required)",
  "Venue verification",
  "Complete",
];

/**
 * Credential revocation renders the exact ordered lifecycle. It shows
 * "Pending user action" (never "Revoked") while user L1 authorization is
 * required, and REVOKED only when the venue confirms. The signer policy is shown
 * disabled throughout the pending state.
 */
export function Revocation({ agentId }: { agentId: number }) {
  const qc = useQueryClient();
  const { data, isLoading } = useRevocationStatus(agentId);
  const request = useRequestRevocation(agentId);
  const ack = useMutation({
    mutationFn: () =>
      purp.post(`/v1/live/agents/${agentId}/credentials/revocation/ack`, {
        body: {},
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["live", "agents", agentId, "revocation"] }),
  });

  const state = data?.state ?? "NONE";
  const pendingUser = !!data?.user_action_required;
  const revoked = state === "REVOKED" && !!data?.venue_confirmed;

  return (
    <section data-testid="revocation" aria-label="Credential revocation">
      <div data-testid="revocation-state" className="text-xs font-semibold">
        {revoked ? "Revoked (venue-confirmed)" : pendingUser ? "Pending user action" : state}
      </div>
      {/* Signer policy is disabled during pending revocation. */}
      <div data-testid="signer-policy" className="text-[11px] text-muted">
        Signer policy: {revoked || state !== "NONE" ? "disabled" : "—"}
      </div>
      <ol className="mt-2 space-y-0.5">
        {LIFECYCLE.map((step, i) => (
          <li key={i} data-testid="revocation-step" className="text-xs">
            {i + 1}. {step}
          </li>
        ))}
      </ol>
      {pendingUser && (
        <div className="mt-2">
          <p data-testid="pending-user-action" className="text-[11px] text-amber-700">
            Pending your L1 wallet authorization — the credential is not revoked until the venue confirms.
          </p>
          <button type="button" data-testid="ack-user-action" onClick={() => ack.mutate()} className="mt-1 rounded border px-2 py-1 text-xs">
            Provide user authorization
          </button>
        </div>
      )}
      <button
        type="button"
        data-testid="request-revocation"
        disabled={isLoading || request.isPending}
        onClick={() => request.mutate({})}
        className="mt-2 rounded bg-red-600 px-2 py-1 text-xs text-white disabled:opacity-50"
      >
        Request credential revocation
      </button>
    </section>
  );
}
