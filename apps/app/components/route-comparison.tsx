"use client";

import { latestTest, pct, TEST_LABEL, usd } from "@/lib/launchpad";
import type { AgentRoute } from "@/lib/types";

/** Side-by-side comparison of the candidate routes.
 *
 * Rows deliberately lead with coverage and method rather than return: comparing
 * a historical result against a replay result as if they were the same kind of
 * evidence is the mistake this table is shaped to prevent.
 */
function RouteComparison({ routes }: { routes: AgentRoute[] }) {
  const tested = routes.filter((r) => latestTest(r.tests)?.status === "complete");
  if (tested.length < 2) {
    return (
      <p className="rounded-lg border border-edge bg-card p-4 text-sm text-muted">
        Test at least two routes to compare them.
      </p>
    );
  }

  const rows: { label: string; render: (route: AgentRoute) => React.ReactNode }[] = [
    {
      label: "Method",
      render: (r) => {
        const t = latestTest(r.tests)!;
        return <span className="text-xs text-muted">{TEST_LABEL[t.test_type]}</span>;
      },
    },
    {
      label: "Data coverage",
      render: (r) => pct(latestTest(r.tests)!.data_coverage, 0),
    },
    {
      label: "Test confidence",
      render: (r) => pct(latestTest(r.tests)!.test_confidence, 0),
    },
    {
      label: "Net return",
      render: (r) => {
        const value = latestTest(r.tests)!.net_return_pct ?? 0;
        return (
          <span className={value >= 0 ? "text-emerald-400" : "text-rose-400"}>{pct(value)}</span>
        );
      },
    },
    { label: "Gross return", render: (r) => pct(latestTest(r.tests)!.gross_return_pct) },
    { label: "Max drawdown", render: (r) => pct(latestTest(r.tests)!.max_drawdown_pct) },
    {
      label: "Risk-adjusted",
      render: (r) => latestTest(r.tests)!.risk_adjusted_return?.toFixed(2) ?? "—",
    },
    { label: "Trades", render: (r) => String(latestTest(r.tests)!.trade_count) },
    { label: "Win rate", render: (r) => pct(latestTest(r.tests)!.win_rate, 0) },
    {
      label: "Fees + slippage + funding",
      render: (r) => {
        const t = latestTest(r.tests)!;
        return usd(t.fees_usd + t.slippage_usd + Math.abs(t.funding_usd));
      },
    },
    {
      label: "Validation",
      render: (r) => <span className="text-xs">{r.validation_status}</span>,
    },
  ];

  return (
    <div className="overflow-x-auto rounded-lg border border-edge">
      <table className="w-full min-w-[520px] text-sm">
        <thead>
          <tr className="border-b border-edge bg-card">
            <th className="p-2.5 text-left text-[11px] uppercase tracking-wide text-muted">
              Measure
            </th>
            {tested.map((route) => (
              <th key={route.id} className="p-2.5 text-left text-sm font-semibold text-ink">
                {route.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label} className="border-b border-edge/60 last:border-0">
              <td className="p-2.5 text-[11px] uppercase tracking-wide text-muted">{row.label}</td>
              {tested.map((route) => (
                <td key={route.id} className="p-2.5 tabular-nums text-ink">
                  {row.render(route)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export { RouteComparison };
