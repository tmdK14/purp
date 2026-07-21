"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Area, AreaChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

import { DecisionDetail } from "@/components/launchpad/decision-detail";
import { api } from "@/lib/api";
import { pct, usd } from "@/lib/launchpad";
import type {
  AgentDecision, AgentDeployment, AgentMetrics, AgentRun,
} from "@/lib/types";

const STATUS_TONE: Record<string, string> = {
  running: "text-emerald-400 border-emerald-500/40",
  paused: "text-amber-400 border-amber-500/40",
  killed: "text-rose-400 border-rose-500/40",
  failed: "text-rose-400 border-rose-500/40",
};

const ACTION_TONE: Record<string, string> = {
  executed: "text-emerald-400",
  rejected: "text-rose-400",
  no_trade: "text-muted",
  skipped: "text-muted",
};

/** The deployed agent: state, positions, decisions, controls.
 *
 * The paper banner is deliberately loud and always present. §2 requires paper
 * and live to be unmistakable, and the moment a user has to *infer* which one
 * they are looking at, the labelling has already failed.
 */
function LiveAgentView({
  deployment, token, onChanged,
}: {
  deployment: AgentDeployment;
  token: string;
  onChanged: () => void;
}) {
  const [decisions, setDecisions] = useState<AgentDecision[]>([]);
  const [runs, setRuns] = useState<AgentRun[]>([]);
  const [metrics, setMetrics] = useState<AgentMetrics[]>([]);
  const [selected, setSelected] = useState<AgentDecision | null>(null);
  const [filter, setFilter] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [d, r, m] = await Promise.all([
        api.deploymentDecisions(token, deployment.id, filter || undefined),
        api.deploymentRuns(token, deployment.id),
        api.deploymentMetrics(token, deployment.id),
      ]);
      setDecisions(d);
      setRuns(r);
      setMetrics(m);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load runtime data.");
    }
  }, [deployment.id, token, filter]);

  useEffect(() => {
    load();
  }, [load]);

  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await action();
      await load();
      onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "That did not work.");
    } finally {
      setBusy(false);
    }
  }

  const curve = metrics.map((m) => ({
    t: new Date(m.timestamp).getTime(),
    equity: m.equity_usd,
  }));
  const latest = deployment.metrics;

  return (
    <div className="space-y-4">
      <div
        className={`rounded-lg border p-3 ${
          deployment.mode === "paper"
            ? "border-sky-500/40 bg-sky-500/5"
            : "border-rose-500/50 bg-rose-500/10"
        }`}
      >
        <p className="text-sm font-semibold text-ink">
          {deployment.mode === "paper"
            ? "Paper trading — no capital at risk"
            : "LIVE — real capital at risk"}
        </p>
        <p className="mt-0.5 text-[11px] text-muted">
          Running the approved specification {deployment.spec_hash.slice(0, 12)}. Every
          number below is {deployment.mode === "paper" ? "simulated" : "real"}.
        </p>
      </div>

      <header className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span
            className={`rounded-full border px-2 py-0.5 text-[10px] uppercase tracking-wide ${
              STATUS_TONE[deployment.status]
            }`}
          >
            {deployment.status}
          </span>
          {deployment.status_reason && (
            <span className="text-[11px] text-muted">{deployment.status_reason}</span>
          )}
          {deployment.next_run_at && deployment.status === "running" && (
            <span className="text-[11px] text-muted">
              next run {new Date(deployment.next_run_at).toLocaleTimeString()}
            </span>
          )}
        </div>
        <div className="flex flex-wrap gap-1.5">
          <Control onClick={() => act(() => api.runDeploymentNow(token, deployment.id))}
            disabled={busy || deployment.status !== "running"}>
            Run now
          </Control>
          {deployment.status === "running" ? (
            <Control onClick={() => act(() => api.pauseDeployment(token, deployment.id))}
              disabled={busy}>
              Pause
            </Control>
          ) : (
            <Control onClick={() => act(() => api.resumeDeployment(token, deployment.id))}
              disabled={busy || ["killed", "failed"].includes(deployment.status)}>
              Resume
            </Control>
          )}
          <Control
            onClick={() => {
              if (
                window.confirm(
                  "Kill this agent? Every open position is closed and it will never run again. This cannot be undone.",
                )
              ) {
                act(() => api.killDeployment(token, deployment.id));
              }
            }}
            disabled={busy || ["killed", "failed"].includes(deployment.status)}
            danger
          >
            Kill
          </Control>
        </div>
      </header>

      {error && (
        <p className="rounded-md border border-rose-500/30 bg-rose-500/5 p-2.5 text-sm text-rose-300">
          {error}
        </p>
      )}

      {latest && (
        <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-edge bg-edge sm:grid-cols-4">
          <Cell label="Equity" value={usd(latest.equity_usd)} />
          <Cell
            label="Net return"
            value={pct(latest.net_return_pct)}
            tone={latest.net_return_pct >= 0 ? "text-emerald-400" : "text-rose-400"}
          />
          <Cell label="Max drawdown" value={pct(latest.max_drawdown_pct)} />
          <Cell label="Open positions" value={String(latest.open_positions)} />
          {/* Closed, not opened: a round trip is only a trade once it has an
              exit, and "Trades 0" beside two open positions reads as a bug. */}
          <Cell label="Closed trades" value={String(latest.trade_count)} />
          <Cell label="Win rate" value={pct(latest.win_rate, 0)} />
          <Cell label="Realised P&L" value={usd(latest.realized_pnl_usd)} />
          <Cell label="Unrealised" value={usd(latest.unrealized_pnl_usd)} />
        </dl>
      )}

      {curve.length > 1 && (
        <div className="rounded-lg border border-edge bg-card p-3">
          <h4 className="mb-2 text-[11px] uppercase tracking-wide text-muted">
            Equity ({deployment.mode})
          </h4>
          <div className="h-40">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={curve} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
                <defs>
                  <linearGradient id="liveEquity" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#ef5ca1" stopOpacity={0.35} />
                    <stop offset="100%" stopColor="#ef5ca1" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <XAxis
                  dataKey="t" type="number" domain={["dataMin", "dataMax"]} scale="time"
                  tickFormatter={(v) => new Date(v).toLocaleTimeString()}
                  stroke="#82828c" fontSize={10} tickLine={false} axisLine={false}
                />
                <YAxis
                  stroke="#82828c" fontSize={10} tickLine={false} axisLine={false} width={54}
                  domain={["auto", "auto"]}
                  tickFormatter={(v) => `$${Math.round(v).toLocaleString()}`}
                />
                <Tooltip
                  contentStyle={{
                    background: "#121214", border: "1px solid #202022",
                    borderRadius: 8, fontSize: 12,
                  }}
                  labelFormatter={(v) => new Date(Number(v)).toLocaleString()}
                  formatter={(v: number) => [usd(v), "Equity"]}
                />
                <Area type="monotone" dataKey="equity" stroke="#ef5ca1" strokeWidth={1.5}
                  fill="url(#liveEquity)" />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

      {deployment.open_positions.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-edge">
          <table className="w-full min-w-[480px] text-xs">
            <thead>
              <tr className="border-b border-edge bg-card text-[10px] uppercase tracking-wide text-muted">
                <th className="p-2 text-left">Market</th>
                <th className="p-2 text-left">Side</th>
                <th className="p-2 text-right">Size</th>
                <th className="p-2 text-right">Entry</th>
                <th className="p-2 text-right">Mark</th>
                <th className="p-2 text-right">Unrealised</th>
              </tr>
            </thead>
            <tbody>
              {deployment.open_positions.map((position) => (
                <tr key={position.symbol} className="border-b border-edge/50 last:border-0">
                  <td className="p-2 text-ink">{position.symbol}</td>
                  <td className="p-2 capitalize text-muted">{position.side}</td>
                  <td className="p-2 text-right tabular-nums text-ink">{usd(position.size_usd)}</td>
                  <td className="p-2 text-right tabular-nums text-muted">
                    {position.entry_price.toFixed(2)}
                  </td>
                  <td className="p-2 text-right tabular-nums text-muted">
                    {position.mark_price?.toFixed(2) ?? "—"}
                  </td>
                  <td
                    className={`p-2 text-right tabular-nums ${
                      position.unrealized_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {usd(position.unrealized_pnl_usd)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {selected && (
        <DecisionDetail
          decision={selected}
          token={token}
          onClose={() => setSelected(null)}
        />
      )}

      <div>
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-ink">Decisions</h3>
          <div className="flex gap-1">
            {[
              ["", "All"],
              ["executed", "Executed"],
              ["rejected", "Rejected"],
              ["no_trade", "No trade"],
            ].map(([value, label]) => (
              <button
                key={value}
                type="button"
                onClick={() => setFilter(value)}
                className={`rounded border px-2 py-0.5 text-[11px] transition-colors ${
                  filter === value
                    ? "border-accent/50 bg-accent/10 text-ink"
                    : "border-edge bg-panel text-muted hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {decisions.length === 0 ? (
          <p className="rounded-lg border border-dashed border-edge p-4 text-center text-xs text-muted">
            {runs.length === 0
              ? "No cycles have run yet."
              : "No decisions match this filter."}
          </p>
        ) : (
          <ul className="space-y-1.5">
            {decisions.map((decision) => (
              <li key={decision.id}>
                <button
                  type="button"
                  onClick={() => setSelected(decision)}
                  className="w-full rounded-lg border border-edge bg-card p-2.5 text-left transition-colors hover:border-accent/40"
                >
                  <div className="flex flex-wrap items-baseline gap-2">
                    <span
                      className={`text-[10px] uppercase tracking-wide ${
                        ACTION_TONE[decision.final_action]
                      }`}
                    >
                      {decision.final_action.replace(/_/g, " ")}
                    </span>
                    <span className="text-xs font-medium text-ink">{decision.symbol}</span>
                    {decision.final_action === "executed" && decision.final_size_usd > 0 && (
                      <span className="text-[11px] text-muted">
                        {usd(decision.final_size_usd)}
                      </span>
                    )}
                    <span className="ml-auto text-[10px] text-muted">
                      {new Date(decision.created_at).toLocaleString()}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-muted">
                    {decision.rationale}
                  </p>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      {runs.length > 0 && (
        <details className="rounded-lg border border-edge bg-card p-3">
          <summary className="cursor-pointer text-xs text-muted hover:text-ink">
            Recent cycles ({runs.length})
          </summary>
          <ul className="mt-2 space-y-1">
            {runs.slice(0, 20).map((run) => (
              <li key={run.id} className="flex flex-wrap items-baseline gap-2 text-[11px]">
                <span
                  className={
                    run.status === "complete"
                      ? "text-emerald-400"
                      : run.status === "failed"
                        ? "text-rose-400"
                        : "text-muted"
                  }
                >
                  {run.status}
                </span>
                <span className="text-muted">
                  {run.markets_evaluated} market(s), {run.decisions_made} decision(s),{" "}
                  {run.duration_ms}ms
                </span>
                {(run.skip_reason || run.error) && (
                  <span className="text-amber-300/80">{run.skip_reason || run.error}</span>
                )}
                <span className="ml-auto text-muted">
                  {new Date(run.started_at).toLocaleTimeString()}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function Control({
  children, onClick, disabled, danger,
}: {
  children: React.ReactNode; onClick: () => void; disabled?: boolean; danger?: boolean;
}) {
  return (
    <button
      type="button" onClick={onClick} disabled={disabled}
      className={`rounded-md border px-2.5 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
        danger
          ? "border-rose-500/40 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20"
          : "border-edge bg-panel text-muted hover:text-ink"
      }`}
    >
      {children}
    </button>
  );
}

function Cell({ label, value, tone = "text-ink" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="bg-card p-3">
      <div className="text-[10px] uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-0.5 text-sm tabular-nums ${tone}`}>{value}</div>
    </div>
  );
}

export { LiveAgentView };
