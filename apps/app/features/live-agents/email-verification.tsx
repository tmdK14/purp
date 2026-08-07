"use client";
import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey, PurpApiError } from "@/lib/purp";
import { useLive } from "@/lib/live/provider";

export function EmailVerification() {
  const { environment, hasSession } = useLive();
  const qc = useQueryClient();
  const readiness = useQuery({
    queryKey: ["live", "email-readiness", environment],
    queryFn: () => purp.get<{ verified: boolean }>("/v1/live/email-readiness", { query: { environment } }),
    enabled: hasSession, // never fetch before a session exists
  });
  const [email, setEmail] = useState("");
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);

  const request = useMutation({
    mutationFn: () => purp.post("/v1/live/email-verification/request", { body: { email }, idempotencyKey: newIdempotencyKey() }),
    onError: (e) => setError(e instanceof PurpApiError ? e.message : "request failed"),
    onSuccess: () => setError(null),
  });
  const confirm = useMutation({
    mutationFn: () => purp.post<{ ok: boolean }>("/v1/live/email-verification/confirm", { body: { token }, idempotencyKey: newIdempotencyKey() }),
    onError: (e) => setError(e instanceof PurpApiError ? `${e.code}: ${e.message}` : "confirm failed"),
    onSuccess: () => { setError(null); qc.invalidateQueries({ queryKey: ["live", "email-readiness", environment] }); },
  });

  return (
    <section data-testid="email-verification" aria-label="Email verification">
      <div data-testid="email-verified" className="text-xs">Verified: {readiness.data?.verified ? "yes" : "no"}</div>
      <div className="mt-2 flex gap-2">
        <input aria-label="Email" value={email} onChange={(e) => setEmail(e.target.value)} className="flex-1 rounded border px-2 py-1 text-xs" />
        <button type="button" data-testid="request-email" onClick={() => request.mutate()} className="rounded border px-2 py-1 text-xs">Send verification</button>
      </div>
      <div className="mt-2 flex gap-2">
        <input aria-label="Verification token" value={token} onChange={(e) => setToken(e.target.value)} className="flex-1 rounded border px-2 py-1 text-xs" />
        <button type="button" data-testid="confirm-email" onClick={() => confirm.mutate()} className="rounded bg-black px-2 py-1 text-xs text-white">Confirm</button>
      </div>
      {error && <p data-testid="email-error" className="mt-1 text-[11px] text-red-600">{error}</p>}
    </section>
  );
}
