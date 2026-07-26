"use client";

import { latestTest, pct, TEST_LABEL, usd } from "@/lib/launchpad";
import type { AgentRoute, TestType } from "@/lib/types";

/** One candidate strategy.
 *
 * Two things this card refuses to do: show a return without the method that
 * produced it, and show a confidence figure that could be mistaken for a
 * probability of profit. Both are labelled at the point of display, not in a
 * footnote — a number seen without its caveat is a number without its caveat.
 */
function RouteCard({
  route, selected, busy, onTest, onApprove, onSelect, onRevise,
}: {
  route: AgentRoute;
  selected: boolean;
  busy: boolean;
  onTest: (type: TestType) => void;
  onApprove: () => void;
  onSelect: () => void;
  onRevise: (instruction: string) => void;
}) {
  const test = latestTest(route.tests);
  const errors = route.validation?.issues?.filter((i) => i.severity === "error") ?? [];
  const warnings = route.validation?.issues?.filter((i) => i.severity === "warning") ?? [];
  const invalid = route.validation_status === "invalid";

  return (
    <article
      className={`rounded-lg border bg-card p-4 transition-colors ${
        selected ? "border-accent/60" : "border-edge"
      } ${route.status === "rejected" ? "opacity-50" : ""}`}
    >
      <header className="flex items-start justify-between gap-3">
        <button type="button" onClick={onSelect} className="min-w-0 flex-1 text-left">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-ink">{route.label}</h3>
            <span className="text-[11px] text-muted">v{route.version}</span>
            {route.status === "selected" && (
              <span className="rounded-full border border-emerald-500/40 px-2 py-0.5 text-[10px] uppercase tracking-wide text-emerald-400">
                Approved
              </span>
            )}
            {route.derivation === "template" && (
              <span
                className="rounded-full border border-edge px-2 py-0.5 text-[10px] uppercase tracking-wide text-muted"
                title="Generated from a built-in template, not tailored to your goal — no model provider is configured."
              >
                Template
              </span>
            )}
          </div>
        </button>
        <StatusPill status={route.validation_status} />
      </header>

      <p className="mt-2 text-sm leading-relaxed text-ink/80">{route.thesis}</p>

      {invalid && (
        <div className="mt-3 rounded-md border border-rose-500/30 bg-rose-500/5 p-2.5">
          <p className="text-[11px] font-medium uppercase tracking-wide text-rose-400">
            Cannot run as specified
          </p>
          <ul className="mt-1 space-y-0.5">
            {errors.map((issue) => (
              <li key={issue.code + issue.message} className="text-xs text-rose-300/90">
                {issue.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {route.unsupported?.length > 0 && (
        <div className="mt-3 rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5">
          <p className="text-[11px] font-medium uppercase tracking-wide text-amber-400">
            Approximated or unsupported
          </p>
          <ul className="mt-1 space-y-0.5">
            {route.unsupported.map((note) => (
              <li key={note} className="text-xs text-amber-200/80">{note}</li>
            ))}
          </ul>
        </div>
      )}

      {test && test.status === "complete" ? (
        <>
          <div className="mt-3 flex items-center gap-2">
            <span className="rounded border border-edge px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-muted">
              {TEST_LABEL[test.test_type]}
            </span>
            {test.period_start && (
              <span className="text-[10px] text-muted">
                {new Date(test.period_start).toLocaleDateString()} –{" "}
                {test.period_end ? new Date(test.period_end).toLocaleDateString() : "now"}
              </span>
            )}
          </div>
          <dl className="mt-2 grid grid-cols-3 gap-px overflow-hidden rounded-md border border-edge bg-edge">
            <Metric
              label="Net return"
              value={pct(test.net_return_pct)}
              tone={(test.net_return_pct ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"}
            />
            <Metric label="Max drawdown" value={pct(test.max_drawdown_pct)} tone="text-ink" />
            <Metric
              label="Risk-adjusted"
              value={test.risk_adjusted_return?.toFixed(2) ?? "—"}
              tone="text-ink"
            />
            <Metric label="Trades" value={String(test.trade_count)} tone="text-ink" />
            <Metric
              label="Costs"
              value={usd(test.fees_usd + test.slippage_usd + Math.abs(test.funding_usd))}
              tone="text-ink"
            />
            <Metric label="Data coverage" value={pct(test.data_coverage, 0)} tone="text-ink" />
          </dl>
          <p className="mt-2 text-[11px] text-muted">
            Test confidence {pct(test.test_confidence, 0)} — how much this{" "}
            <em>measurement</em> can be trusted, given sample size and data coverage. It is
            not a probability of making money.
          </p>
          {test.failure_cases.length > 0 && (
            <ul className="mt-2 space-y-1">
              {test.failure_cases.slice(0, 3).map((item) => (
                <li key={item} className="flex gap-1.5 text-[11px] leading-snug text-amber-200/70">
                  <span aria-hidden>▲</span>
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        <p className="mt-3 text-xs text-muted">
          {test?.status === "failed"
            ? `Last test failed: ${test.error}`
            : "Not tested yet."}
        </p>
      )}

      <footer className="mt-3 flex flex-wrap gap-1.5 border-t border-edge pt-3">
        <Action onClick={() => onTest("historical")} disabled={busy || invalid}>
          Test
        </Action>
        <Action onClick={() => onTest("replay")} disabled={busy || invalid}>
          Replay
        </Action>
        <Action
          onClick={() => {
            const instruction = window.prompt(
              `Describe the change to ${route.label}. This creates a new version; v${route.version} is kept.`,
            );
            if (instruction?.trim()) onRevise(instruction.trim());
          }}
          disabled={busy}
        >
          Modify
        </Action>
        <Action
          onClick={onApprove}
          disabled={busy || invalid || !test || test.status !== "complete"}
          title={
            invalid
              ? "This route failed validation."
              : !test || test.status !== "complete"
                ? "Run a test before approving."
                : undefined
          }
          primary
        >
          {route.status === "selected" ? "Approved" : "Approve"}
        </Action>
      </footer>
    </article>
  );
}

function StatusPill({ status }: { status: string }) {
  const tone =
    status === "valid"
      ? "border-emerald-500/40 text-emerald-400"
      : status === "approximated"
        ? "border-amber-500/40 text-amber-400"
        : "border-rose-500/40 text-rose-400";
  return (
    <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] uppercase tracking-wide ${tone}`}>
      {status || "unchecked"}
    </span>
  );
}

function Metric({ label, value, tone }: { label: string; value: string; tone: string }) {
  return (
    <div className="bg-card p-2">
      <div className="text-[10px] uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-0.5 text-sm tabular-nums ${tone}`}>{value}</div>
    </div>
  );
}

function Action({
  children, onClick, disabled, primary, title,
}: {
  children: React.ReactNode; onClick: () => void; disabled?: boolean;
  primary?: boolean; title?: string;
}) {
  return (
    <button
      type="button" onClick={onClick} disabled={disabled} title={title}
      className={`rounded-md border px-2.5 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
        primary
          ? "border-accent/50 bg-accent/10 text-ink hover:bg-accent/20"
          : "border-edge bg-panel text-muted hover:text-ink"
      }`}
    >
      {children}
    </button>
  );
}

export { RouteCard };
