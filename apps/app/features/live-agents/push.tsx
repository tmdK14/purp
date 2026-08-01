"use client";
import React, { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "@/lib/purp";
import { usePushReadiness } from "@/lib/live/hooks";
import { useLive } from "@/lib/live/provider";

export function PushSubscriptions() {
  const { environment } = useLive();
  const qc = useQueryClient();
  const readiness = usePushReadiness(environment);
  const [endpoint, setEndpoint] = useState("");
  const invalidate = () => qc.invalidateQueries({ queryKey: ["live", "push", environment] });
  const body = (endpoint_ref: string) => ({ body: { provider: "webpush", endpoint_ref }, idempotencyKey: newIdempotencyKey() });
  const register = useMutation({ mutationFn: (r: string) => purp.post("/v1/live/push-subscriptions", { ...body(r), query: { environment } }), onSuccess: invalidate });
  const test = useMutation({ mutationFn: (r: string) => purp.post("/v1/live/push-subscriptions/test", { ...body(r), query: { environment } }), onSuccess: invalidate });
  const revoke = useMutation({ mutationFn: (r: string) => purp.post("/v1/live/push-subscriptions/revoke", { ...body(r), query: { environment } }), onSuccess: invalidate });

  const permission = typeof Notification !== "undefined" ? Notification.permission : "unsupported";
  return (
    <section data-testid="push" aria-label="Push subscriptions">
      <div data-testid="push-ready" className="text-xs">Ready: {readiness.data?.ready ? "yes" : "no"} · <span data-testid="tested-count">{readiness.data?.tested_device_count ?? 0}</span> tested device(s)</div>
      <div className="text-[11px] text-muted">Browser permission: {permission}</div>
      <div className="mt-2 flex gap-2">
        <input aria-label="Device endpoint" value={endpoint} onChange={(e) => setEndpoint(e.target.value)} className="flex-1 rounded border px-2 py-1 text-xs" />
        <button type="button" data-testid="register-push" onClick={() => register.mutate(endpoint)} className="rounded border px-2 py-1 text-xs">Register</button>
        <button type="button" data-testid="test-push" onClick={() => test.mutate(endpoint)} className="rounded border px-2 py-1 text-xs">Test</button>
        <button type="button" data-testid="revoke-push" onClick={() => revoke.mutate(endpoint)} className="rounded border px-2 py-1 text-xs">Revoke</button>
      </div>
    </section>
  );
}
