"use client";

import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { pct, usd } from "@/lib/launchpad";
import type { AgentDecision, DecisionEvidence } from "@/lib/types";

const ACTION_TONE: Record<string, string> = {
  executed: "text-emerald-400 border-emerald-500/40",
  rejected: "text-rose-400 border-rose-500/40",
  no_trade: "text-muted border-edge",
  skipped: "text-muted border-edge",
};

const FRESHNESS_TONE: Record<string, string> = {
  fresh: "text-emerald-400",
  aging: "text-amber-400",
  stale: "text-rose-400",
  unknown: "text-muted",
};

/** One decision, fully unpacked (§12).
 *
 * Rejections and no-trades get the same treatment as fills. A record showing an
 * apparent opportunity the risk engine refused is often the most useful thing
 * in the log, so it is never rendered as a lesser event.
 */
function DecisionDetail({
  decision, token, onClose,
}: { decision: AgentDecision; token: string; onClose: () => void }) {
  const [evidence, setEvidence] = useState<DecisionEvidence | null>(null);
  const [explanation, setExplanation] = useState<string>("");
  const [explaining, setExplaining] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setEvidence(null);
    setExplanation("");
    api
      .decisionEvidence(token, decision.id)
      .then(setEvidence)
      .catch((err) => setError(err instanceof Error ? err.message : "Could not load evidence."));
  }, [decision.id, token]);

  async function explain() {
    setExplaining(true);
    try {
      const result = await api.explainDecision(token, decision.id);
      setExplanation(result.explanation);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not explain this decision.");
    } finally {
      setExplaining(false);
    }
  }

  return (
    <div className="space-y-4 rounded-lg border border-edge bg-card p-4">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`rounded-full border px-2 py-0.5 text-[10px] uppercase tracking-wide ${
                ACTION_TONE[decision.final_action] ?? "border-edge text-muted"
              }`}
            >
              {decision.final_action.replace(/_/g, " ")}
            </span>
            <h3 className="text-sm font-semibold text-ink">
              {decision.symbol} {decision.side && `· ${decision.side}`}
            </h3>
            {decision.paper && (
              <span className="rounded-full border border-sky-500/40 px-2 py-0.5 text-[10px] uppercase tracking-wide text-sky-400">
                Paper
              </span>
            )}
          </div>
          <p className="mt-1 text-[11px] text-muted">
            {new Date(decision.created_at).toLocaleString()}
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="rounded-md border border-edge px-2 py-1 text-xs text-muted hover:text-ink"
        >
          Close
        </button>
      </header>

      <p className="text-sm leading-relaxed text-ink/90">{decision.rationale}</p>

      {decision.rejection_reason && (
        <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5">
          <p className="text-[11px] uppercase tracking-wide text-amber-400">What stopped it</p>
          <p className="mt-0.5 text-sm text-amber-100/90">{decision.rejection_reason}</p>
        </div>
      )}

      <div>
        <button
          type="button"
          onClick={explain}
          disabled={explaining}
          className="rounded-md border border-edge bg-panel px-2.5 py-1 text-xs text-ink hover:border-accent/50 disabled:opacity-40"
        >
          {explaining ? "Explaining…" : "Explain this decision"}
        </button>
        {explanation && (
          <p className="mt-2 rounded-md border border-edge bg-panel p-2.5 text-sm leading-relaxed text-ink/90">
            {explanation}
          </p>
        )}
      </div>

      {decision.final_action === "executed" && (
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-md border border-edge bg-edge sm:grid-cols-4">
          <Cell label="Size" value={usd(decision.final_size_usd)} />
          <Cell label="Fill price" value={decision.fill_price?.toFixed(2) ?? "—"} />
          <Cell label="Fees + slippage" value={usd(decision.fees_usd + decision.slippage_usd)} />
          <Cell
            label="Realised P&L"
            value={usd(decision.realized_pnl_usd)}
            tone={decision.realized_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"}
          />
        </dl>
      )}

      {decision.triggered_rules.length > 0 && (
        <Section title="Rules that fired">
          <ul className="space-y-0.5">
            {decision.triggered_rules.map((rule) => (
              <li key={rule} className="font-mono text-[11px] text-ink/80">
                {rule}
              </li>
            ))}
          </ul>
        </Section>
      )}

      {Object.keys(decision.calculations).length > 0 && (
        <Section title="Values at that moment">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3">
            {Object.entries(decision.calculations).map(([name, value]) => (
              <div key={name} className="flex justify-between gap-2">
                <dt className="font-mono text-[11px] text-muted">{name}</dt>
                <dd className="font-mono text-[11px] tabular-nums text-ink">
                  {value == null ? "—" : Number(value).toPrecision(6)}
                </dd>
              </div>
            ))}
          </dl>
        </Section>
      )}

      {decision.risk_checks.length > 0 && (
        <Section title="Risk checks">
          <ul className="space-y-1">
            {decision.risk_checks.map((check) => (
              <li key={check.name} className="flex items-start gap-2 text-[11px]">
                <span
                  aria-hidden
                  className={check.passed ? "text-emerald-400" : "text-rose-400"}
                >
                  {check.passed ? "✓" : "✕"}
                </span>
                <span className="text-muted">
                  <span className="text-ink">{check.name.replace(/_/g, " ")}</span>
                  {check.detail && ` — ${check.detail}`}
                </span>
              </li>
            ))}
          </ul>
        </Section>
      )}

      {error && <p className="text-xs text-rose-400">{error}</p>}

      {evidence && (
        <>
          {evidence.conflicts.length > 0 && (
            <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5">
              <p className="text-[11px] uppercase tracking-wide text-amber-400">Worth knowing</p>
              <ul className="mt-1 space-y-0.5">
                {evidence.conflicts.map((conflict) => (
                  <li key={conflict} className="text-[11px] text-amber-100/85">
                    {conflict}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <Section title={`Evidence (${evidence.sources.length})`}>
            <ul className="space-y-1.5">
              {evidence.sources.map((source) => (
                <li key={source.id} className="rounded border border-edge bg-panel p-2">
                  <div className="flex flex-wrap items-baseline gap-2">
                    <span className="rounded border border-edge px-1.5 py-0.5 text-[9px] uppercase tracking-wide text-muted">
                      {source.role}
                    </span>
                    <span className="text-[11px] text-ink">{source.extracted_fact}</span>
                    <span className="font-mono text-[11px] tabular-nums text-accent">
                      {source.observed_value}
                    </span>
                    <span className={`ml-auto text-[10px] ${FRESHNESS_TONE[source.freshness]}`}>
                      {source.freshness}
                      {source.age_seconds != null && ` · ${Math.round(source.age_seconds)}s old`}
                    </span>
                  </div>
                  <div className="mt-0.5 flex items-center gap-2 text-[10px] text-muted">
                    <span>{source.origin || source.provider}</span>
                    {source.influence !== "context" && (
                      <span className="text-ink/70">{source.influence}</span>
                    )}
                    {source.canonical_url && (
                      <a
                        href={source.canonical_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="ml-auto text-accent hover:underline"
                      >
                        Open source ↗
                      </a>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </Section>
        </>
      )}
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <h4 className="mb-1.5 text-[11px] uppercase tracking-wide text-muted">{title}</h4>
      {children}
    </div>
  );
}

function Cell({ label, value, tone = "text-ink" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="bg-card p-2">
      <div className="text-[10px] uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-0.5 text-sm tabular-nums ${tone}`}>{value}</div>
    </div>
  );
}

export { DecisionDetail };
