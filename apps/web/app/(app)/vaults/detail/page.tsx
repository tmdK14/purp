"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { api } from "@/lib/api";
import type { StrategyDetail } from "@/lib/types";

function DetailContent() {
  const id = Number(useSearchParams().get("id"));
  const [detail, setDetail] = useState<StrategyDetail | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    if (!Number.isFinite(id) || id <= 0) {
      setError(true);
      return;
    }
    api.strategyDetail(id).then(setDetail).catch(() => setError(true));
  }, [id]);

  if (error) return <State text="This strategy could not be loaded." />;
  if (!detail) return <State text="Reading strategy history…" />;

  const strategy = detail.strategy;
  const chart = detail.history.map((point) => ({
    ...point,
    date: new Date(point.timestamp).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
  }));

  return (
    <div className="mx-auto max-w-[1200px] px-4 py-7">
      <Link href="/vaults" className="text-xs text-muted hover:text-ink">← Agent Vaults</Link>
      <div className="mt-5 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <div className="font-mono text-sm font-bold text-accent">{strategy.coin}</div>
          <h1 className="mt-1 text-3xl font-bold text-ink">{strategy.name}</h1>
          <p className="mt-2 max-w-2xl text-sm text-muted">{strategy.description}</p>
        </div>
        <span className="w-fit rounded-full border border-amber-400/25 bg-amber-400/5 px-3 py-1.5 text-xs text-amber-300">
          {strategy.paper ? "Forward paper" : strategy.status.replace("_", " ")}
        </span>
      </div>

      <div className="mt-6 grid grid-cols-2 gap-3 md:grid-cols-5">
        <Metric label="Net return" value={`${strategy.return_pct >= 0 ? "+" : ""}${strategy.return_pct.toFixed(2)}%`} />
        <Metric label="Vs hold" value={`${strategy.vs_hold_pct >= 0 ? "+" : ""}${strategy.vs_hold_pct.toFixed(2)}%`} />
        <Metric label="Max drawdown" value={`-${strategy.max_drawdown_pct.toFixed(2)}%`} />
        <Metric label="Effective voices" value={strategy.effective_voices.toFixed(1)} />
        <Metric label="Modeled costs" value={`$${strategy.modeled_costs.total_usd.toFixed(2)}`} />
      </div>

      <section className="mt-5 rounded-2xl border border-edge bg-card p-4">
        <div className="mb-4 flex items-center justify-between">
          <h2 className="font-semibold text-ink">Vault vs holding</h2>
          <span className="text-xs text-muted">Forward recorded · after modeled costs</span>
        </div>
        <div className="h-72">
          {chart.length > 1 ? (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chart}>
                <CartesianGrid stroke="#202022" vertical={false} />
                <XAxis dataKey="date" stroke="#82828c" tick={{ fontSize: 11 }} />
                <YAxis stroke="#82828c" tick={{ fontSize: 11 }} domain={["auto", "auto"]} />
                <Tooltip contentStyle={{ background: "#121214", border: "1px solid #202022" }} />
                <Line type="monotone" dataKey="nav" stroke="#ef5ca1" strokeWidth={2} dot={false} name="Vault" />
                <Line type="monotone" dataKey="hold_nav" stroke="#82828c" strokeWidth={1.5} dot={false} name="Hold" />
              </LineChart>
            </ResponsiveContainer>
          ) : <State text="The chart appears after two forward observations." compact />}
        </div>
      </section>

      <div className="mt-5 grid gap-5 lg:grid-cols-[1.3fr_0.7fr]">
        <section className="rounded-2xl border border-edge bg-card p-4">
          <h2 className="font-semibold text-ink">Who&apos;s driving it</h2>
          <div className="mt-3 divide-y divide-edge">
            {detail.drivers.length === 0 ? <p className="py-8 text-center text-sm text-muted">No eligible positioned wallets yet.</p> : null}
            {detail.drivers.map((driver) => (
              <div key={driver.wallet_id} className="grid grid-cols-[1fr_auto_auto] items-center gap-4 py-3 text-sm">
                <div>
                  <div className="font-mono text-xs text-ink">{driver.label || `${driver.address.slice(0, 6)}…${driver.address.slice(-4)}`}</div>
                  <div className="mt-1 text-xs text-muted">{(driver.conviction * 100).toFixed(0)}% of account · ${driver.notional_usd.toLocaleString()}</div>
                </div>
                <span className={driver.side === "long" ? "text-emerald-400" : "text-rose-400"}>{driver.side}</span>
                <span className="font-mono text-muted">{driver.skill_score.toFixed(0)}</span>
              </div>
            ))}
          </div>
        </section>

        <section className="rounded-2xl border border-edge bg-card p-4 text-sm">
          <h2 className="font-semibold text-ink">Costs and constraints</h2>
          <dl className="mt-4 space-y-3 text-muted">
            <Row label="Funding modeled" value={`$${strategy.modeled_costs.funding_usd.toFixed(2)}`} />
            <Row label="Execution modeled" value={`$${strategy.modeled_costs.execution_usd.toFixed(2)}`} />
            <Row label="Execution fee" value={`${(strategy.fees.execution_fee_bps / 100).toFixed(2)}%`} />
            <Row label="Performance fee" value={`${(strategy.fees.performance_fee_bps / 100).toFixed(1)}%`} />
            <Row label="Minimum" value={`$${strategy.minimum_allocation_usd.toLocaleString()}`} />
            <Row label="Current" value={strategy.current_allocation === 0 ? "Cash" : `${Math.abs(strategy.current_allocation * 100).toFixed(0)}% ${strategy.current_allocation > 0 ? "long" : "short"}`} />
          </dl>
          <p className="mt-5 border-t border-edge pt-4 text-xs leading-5 text-muted">{strategy.disclaimer}</p>
        </section>
      </div>
    </div>
  );
}

export default function VaultDetailPage() {
  return <Suspense fallback={<State text="Loading…" />}><DetailContent /></Suspense>;
}

function Metric({ label, value }: { label: string; value: string }) {
  return <div className="rounded-xl border border-edge bg-card p-3"><div className="text-[10px] uppercase tracking-wider text-muted">{label}</div><div className="mt-1 font-mono text-base font-semibold text-ink">{value}</div></div>;
}

function Row({ label, value }: { label: string; value: string }) {
  return <div className="flex justify-between gap-3"><dt>{label}</dt><dd className="font-mono text-ink">{value}</dd></div>;
}

function State({ text, compact = false }: { text: string; compact?: boolean }) {
  return <div className={`flex items-center justify-center text-center text-sm text-muted ${compact ? "h-full" : "min-h-[50vh]"}`}>{text}</div>;
}
