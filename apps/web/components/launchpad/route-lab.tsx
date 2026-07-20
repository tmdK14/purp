"use client";

import { useState } from "react";

import { RouteCard } from "@/components/launchpad/route-card";
import { RouteComparison } from "@/components/launchpad/route-comparison";
import { TestResults } from "@/components/launchpad/test-results";
import { latestTest } from "@/lib/launchpad";
import type { AgentRoute, TestType } from "@/lib/types";

type View = "cards" | "compare" | "detail";

/** The Route Lab: candidates, their tests, and the choice between them. */
function RouteLab({
  routes, selectedId, onSelect, onGenerate, onTest, onApprove, onRevise, busy, templatesOnly,
}: {
  routes: AgentRoute[];
  selectedId: number | null;
  onSelect: (id: number) => void;
  onGenerate: () => void;
  onTest: (routeId: number, type: TestType) => void;
  onApprove: (routeId: number) => void;
  onRevise: (routeId: number, instruction: string) => void;
  busy: boolean;
  templatesOnly: boolean;
}) {
  const [view, setView] = useState<View>("cards");
  const selected = routes.find((r) => r.id === selectedId) ?? routes[0] ?? null;

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-ink">Route Lab</h2>
          <p className="text-xs text-muted">
            Candidate methods for reaching your goal. Test them, then approve one.
          </p>
        </div>
        <div className="flex gap-1">
          {(["cards", "compare", "detail"] as View[]).map((option) => (
            <button
              key={option}
              type="button"
              onClick={() => setView(option)}
              className={`rounded-md border px-2.5 py-1 text-xs capitalize transition-colors ${
                view === option
                  ? "border-accent/50 bg-accent/10 text-ink"
                  : "border-edge bg-panel text-muted hover:text-ink"
              }`}
            >
              {option}
            </button>
          ))}
          <button
            type="button"
            onClick={onGenerate}
            disabled={busy}
            className="rounded-md border border-edge bg-panel px-2.5 py-1 text-xs text-ink transition-colors hover:border-accent/50 disabled:opacity-40"
          >
            {busy ? "Working…" : routes.length ? "Regenerate" : "Generate routes"}
          </button>
        </div>
      </header>

      {templatesOnly && routes.length > 0 && (
        <p className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5 text-xs text-amber-200/85">
          No model provider is configured on this deployment, so these are built-in
          templates rather than strategies tailored to your goal. They are real and
          fully testable, but they were not written from what you asked for.
        </p>
      )}

      {routes.length === 0 ? (
        <div className="rounded-lg border border-dashed border-edge p-6 text-center">
          <p className="text-sm text-ink">No routes yet.</p>
          <p className="mt-1 text-xs text-muted">
            Generate candidates once the interpretation above looks right.
          </p>
        </div>
      ) : view === "compare" ? (
        <RouteComparison routes={routes} />
      ) : view === "detail" ? (
        <TestResults test={selected ? latestTest(selected.tests) : null} />
      ) : (
        <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
          {routes.map((route) => (
            <RouteCard
              key={route.id}
              route={route}
              selected={route.id === selected?.id}
              busy={busy}
              onSelect={() => onSelect(route.id)}
              onTest={(type) => onTest(route.id, type)}
              onApprove={() => onApprove(route.id)}
              onRevise={(instruction) => onRevise(route.id, instruction)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export { RouteLab };
