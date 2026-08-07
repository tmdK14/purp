"use client";

import {
  Area, AreaChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";

import { pct, TEST_BLURB, TEST_LABEL, usd } from "@/lib/launchpad";
import type { RouteTest } from "@/lib/types";

/** Full detail for one test: how it was produced, what it cost, where it broke. */
function TestResults({ test }: { test: RouteTest | null }) {
  if (!test) {
    return (
      <p className="rounded-lg border border-edge bg-card p-4 text-sm text-muted">
        Select a route and run a test to see results here.
      </p>
    );
  }
  if (test.status === "failed") {
    return (
      <div className="rounded-lg border border-rose-500/30 bg-rose-500/5 p-4">
        <h3 className="text-sm font-semibold text-rose-400">Test failed</h3>
        <p className="mt-1 text-sm text-rose-200/80">{test.error}</p>
      </div>
    );
  }
  if (test.status !== "complete") {
    return (
      <p className="rounded-lg border border-edge bg-card p-4 text-sm text-muted">
        Test {test.status}…
      </p>
    );
  }

  const curve = test.equity_curve.map((point) => ({
    t: new Date(point.t).getTime(),
    equity: point.equity,
  }));
  const costs = test.fees_usd + test.slippage_usd + Math.abs(test.funding_usd);

  return (
    <div className="space-y-4">
      <header className="rounded-lg border border-edge bg-card p-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded border border-accent/40 bg-accent/10 px-2 py-0.5 text-[11px] uppercase tracking-wide text-ink">
            {TEST_LABEL[test.test_type]}
          </span>
          <span className="rounded border border-edge px-2 py-0.5 text-[11px] uppercase tracking-wide text-muted">
            Historical backtest — not live · not predictive
          </span>
        </div>
        <p className="mt-2 text-xs text-muted">{TEST_BLURB[test.test_type]}</p>
        <p className="mt-1 text-xs text-muted">Cost model: {test.cost_model}</p>
      </header>

      {curve.length > 1 && (
        <div className="rounded-lg border border-edge bg-card p-3">
          <h4 className="mb-2 text-[11px] uppercase tracking-wide text-muted">Equity curve</h4>
          <div className="h-44">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={curve} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
                <defs>
                  <linearGradient id="equityFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#ef5ca1" stopOpacity={0.35} />
                    <stop offset="100%" stopColor="#ef5ca1" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <XAxis
                  dataKey="t" type="number" domain={["dataMin", "dataMax"]} scale="time"
                  tickFormatter={(v) => new Date(v).toLocaleDateString()}
                  stroke="#82828c" fontSize={10} tickLine={false} axisLine={false}
                />
                <YAxis
                  stroke="#82828c" fontSize={10} tickLine={false} axisLine={false}
                  width={54} domain={["auto", "auto"]}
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
                <Area
                  type="monotone" dataKey="equity" stroke="#ef5ca1" strokeWidth={1.5}
                  fill="url(#equityFill)"
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-edge bg-edge sm:grid-cols-4">
        <Cell label="Net return" value={pct(test.net_return_pct)}
          tone={(test.net_return_pct ?? 0) >= 0 ? "text-emerald-400" : "text-rose-400"} />
        <Cell label="Gross return" value={pct(test.gross_return_pct)} />
        <Cell label="Max drawdown" value={pct(test.max_drawdown_pct)} />
        <Cell label="Risk-adjusted" value={test.risk_adjusted_return?.toFixed(2) ?? "—"} />
        <Cell label="Trades" value={String(test.trade_count)} />
        <Cell label="Win rate" value={pct(test.win_rate, 0)} />
        <Cell label="Total costs" value={usd(costs)} />
        <Cell label="Data coverage" value={pct(test.data_coverage, 0)} />
      </dl>

      <div className="rounded-lg border border-edge bg-card p-4">
        <h4 className="text-sm font-semibold text-ink">Where this could break</h4>
        <p className="mt-0.5 text-[11px] text-muted">
          Reported whether or not the result looks good.
        </p>
        {test.failure_cases.length === 0 ? (
          <p className="mt-2 text-sm text-muted">No specific failure cases identified.</p>
        ) : (
          <ul className="mt-2 space-y-1.5">
            {test.failure_cases.map((item) => (
              <li key={item} className="flex gap-2 text-sm leading-snug text-amber-200/85">
                <span aria-hidden className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-current" />
                <span>{item}</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {test.trades.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-edge">
          <table className="w-full min-w-[560px] text-xs">
            <thead>
              <tr className="border-b border-edge bg-card text-[10px] uppercase tracking-wide text-muted">
                <th className="p-2 text-left">Side</th>
                <th className="p-2 text-left">Entry</th>
                <th className="p-2 text-left">Exit</th>
                <th className="p-2 text-right">Net P&L</th>
                <th className="p-2 text-right">Costs</th>
                <th className="p-2 text-left">Reason</th>
              </tr>
            </thead>
            <tbody>
              {test.trades.slice(0, 50).map((trade, index) => (
                <tr key={index} className="border-b border-edge/50 last:border-0">
                  <td className="p-2 capitalize text-ink">{trade.side}</td>
                  <td className="p-2 tabular-nums text-muted">
                    {new Date(trade.entry_at).toLocaleString()} @ {trade.entry_price.toFixed(2)}
                  </td>
                  <td className="p-2 tabular-nums text-muted">
                    {trade.exit_at
                      ? `${new Date(trade.exit_at).toLocaleString()} @ ${trade.exit_price?.toFixed(2)}`
                      : "open"}
                  </td>
                  <td
                    className={`p-2 text-right tabular-nums ${
                      trade.net_pnl_usd >= 0 ? "text-emerald-400" : "text-rose-400"
                    }`}
                  >
                    {usd(trade.net_pnl_usd)}
                  </td>
                  <td className="p-2 text-right tabular-nums text-muted">
                    {usd(trade.fees_usd + trade.slippage_usd + Math.abs(trade.funding_usd))}
                  </td>
                  <td className="p-2 text-muted">{trade.exit_reason.replace(/_/g, " ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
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

export { TestResults };
