"use client";
import React, { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { purp, newIdempotencyKey } from "@/lib/purp";
import { useStrategyVersions } from "@/lib/live/hooks";

/** Strategy versions: list, create an immutable new version, and activate one
 * (which takes effect at the NEXT decision cycle — never retroactive). */
export function StrategyVersions({ agentId }: { agentId: number }) {
  const qc = useQueryClient();
  const versions = useStrategyVersions(agentId);
  const [label, setLabel] = useState("");

  const create = useMutation({
    mutationFn: (body: { version_label: string; strategy_config: Record<string, unknown> }) =>
      purp.post(`/v1/live/agents/${agentId}/strategy-versions`, {
        body,
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["live", "agents", agentId, "strategy-versions"] });
      qc.invalidateQueries({ queryKey: ["live", "agents", agentId] });
    },
  });

  const activate = useMutation({
    mutationFn: (versionId: number) =>
      purp.post(`/v1/live/agents/${agentId}/strategy-versions/${versionId}/activate`, {
        body: {},
        idempotencyKey: newIdempotencyKey(),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["live", "agents", agentId] });
      qc.invalidateQueries({ queryKey: ["live", "agents", agentId, "strategy-versions"] });
    },
  });

  return (
    <section data-testid="strategy-versions" aria-label="Strategy versions">
      <ul>
        {(versions.data ?? []).map((v) => (
          <li key={v.id} data-testid="strategy-version" className="flex items-center justify-between text-xs">
            <span>
              v{v.version_number} · {v.version_label || "(no label)"} · {v.content_hash.slice(0, 8)}
            </span>
            <button
              type="button"
              data-testid={`activate-${v.id}`}
              onClick={() => activate.mutate(v.id!)}
              className="rounded border px-2 py-0.5"
            >
              Activate (next cycle)
            </button>
          </li>
        ))}
      </ul>
      <div className="mt-2 flex gap-2">
        <input
          aria-label="Version label"
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          className="flex-1 rounded border px-2 py-1 text-xs"
        />
        <button
          type="button"
          data-testid="create-version"
          disabled={create.isPending}
          onClick={() => create.mutate({ version_label: label, strategy_config: {} })}
          className="rounded bg-black px-3 py-1 text-xs text-white disabled:opacity-50"
        >
          {create.isPending ? "Creating…" : "New version"}
        </button>
      </div>
      <p className="mt-1 text-[11px] text-muted/70">
        A strategy edit while running creates an immutable new version; activation applies at the next decision cycle.
      </p>
    </section>
  );
}
