"use client";
import React from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "@/lib/purp";
import { useNotifications } from "@/lib/live/hooks";
import { useLive } from "@/lib/live/provider";

/** Notification center: material events (already deduplicated by the backend by
 * incident+type+material_state_version+channel — one entry per material key, not
 * per retry). A delivery failure is shown as a delivery state and NEVER implies
 * that emergency handling stopped. */
export function NotificationCenter() {
  const { environment } = useLive();
  const qc = useQueryClient();
  const { data } = useNotifications(environment);
  const markRead = useMutation({
    mutationFn: (id: number) => purp.post(`/v1/live/notifications/${id}/read`, { body: {}, idempotencyKey: newIdempotencyKey() }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["live", "notifications", environment] }),
  });
  const items = data?.notifications ?? [];
  const unread = items.filter((n) => n.unread).length;
  return (
    <section data-testid="notification-center" aria-label="Notifications">
      <div data-testid="unread-count" className="text-xs">Unread: {unread}</div>
      <ul className="mt-2 space-y-1">
        {items.map((n) => (
          <li key={n.id} data-testid="notification" data-unread={n.unread ? "true" : "false"} className="text-xs">
            <span className="font-medium">{n.event_type}</span> · incident {n.incident_id} · v{n.material_state_version} · {n.channel} · {n.final_status}
            {n.unread && <button type="button" data-testid={`read-${n.id}`} onClick={() => markRead.mutate(n.id)} className="ml-2 rounded border px-1 text-[10px]">Mark read</button>}
          </li>
        ))}
      </ul>
      <p className="mt-1 text-[11px] text-muted/70">A failed notification delivery does not stop emergency handling.</p>
    </section>
  );
}
