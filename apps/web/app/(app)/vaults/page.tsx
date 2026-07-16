"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { api } from "@/lib/api";
import type { StrategyMarketplace } from "@/lib/types";

const pct = (value: number) => `${value >= 0 ? "+" : ""}${value.toFixed(1)}%`;
const tone = (value: number) => (value > 0 ? "text-emerald-400" : value < 0 ? "text-rose-400" : "text-muted");

export default function VaultsPage() {
  const [strategies, setStrategies] = useState<StrategyMarketplace[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    api
      .strategies()
      .then(setStrategies)
      .catch(() => setError(true))
      .finally(() => setLoading(false));
  }, []);

  return (
    <div className="mx-auto max-w-[1400px] px-4 py-8">
      <div className="mb-7 flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p className="mb-2 text-xs font-semibold uppercase tracking-[0.18em] text-accent">Agentic strategies</p>
          <h1 className="text-3xl font-bold tracking-tight text-ink">Smart Money Vaults</h1>
          <p className="mt-2 max-w-2xl text-sm leading-6 text-muted">
            Forward-recorded wallet consensus strategies, bounded by Purp execution and risk policies.
          </p>
        </div>
        <div className="rounded-full border border-amber-400/25 bg-amber-400/5 px-3 py-1.5 text-xs text-amber-300">
          Paper vaults accept no deposits
        </div>
      </div>

      {loading ? <State text="Reading strategy records…" /> : null}
      {error ? <State text="Vault data is temporarily unavailable." /> : null}
      {!loading && !error && strategies.length === 0 ? (
        <State text="No strategies have been published yet. Forward tracking begins when the first cohort is listed." />
      ) : null}

      <div className="grid gap-4 lg:grid-cols-2">
        {strategies.map((strategy) => (
          <article key={strategy.strategy_id} className="rounded-2xl border border-edge bg-panel p-5 shadow-sm">
            <div className="flex items-start justify-between gap-4">
              <div>
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm font-bold text-accent">{strategy.coin}</span>
                  <span className="rounded-full border border-edge px-2 py-0.5 text-[10px] uppercase tracking-wider text-muted">
                    {strategy.status.replace("_", " ")}
                  </span>
                </div>
                <h2 className="mt-2 text-xl font-semibold text-ink">{strategy.name}</h2>
                <p className="mt-1 text-sm leading-5 text-muted">{strategy.description}</p>
              </div>
              <div className="text-right">
                <div className={`font-mono text-2xl font-bold tabular-nums ${tone(strategy.return_pct)}`}>
                  {pct(strategy.return_pct)}
                </div>
                <div className="text-[11px] uppercase tracking-wider text-muted">since inception</div>
              </div>
            </div>

            <div className="mt-5 grid grid-cols-3 gap-px overflow-hidden rounded-xl border border-edge bg-edge sm:grid-cols-6">
              <Metric label="Vs hold" value={pct(strategy.vs_hold_pct)} valueClass={tone(strategy.vs_hold_pct)} />
              <Metric label="Drawdown" value={pct(-strategy.max_drawdown_pct)} valueClass="text-rose-400" />
              <Metric label="Allocation" value={`${Math.abs(strategy.current_allocation * 100).toFixed(0)}% ${strategy.current_allocation > 0 ? "long" : strategy.current_allocation < 0 ? "short" : "cash"}`} />
              <Metric label="Voices" value={strategy.effective_voices.toFixed(1)} />
              <Metric label="Days" value={strategy.track_days.toFixed(0)} />
              <Metric label="Turnover" value={`${strategy.turnover.toFixed(1)}×`} />
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-edge pt-4 text-xs text-muted">
              <span>
                Fees: {(strategy.fees.execution_fee_bps / 100).toFixed(2)}% execution · {(strategy.fees.performance_fee_bps / 100).toFixed(1)}% performance
              </span>
              <span>{strategy.contributing_wallets} contributing wallets</span>
            </div>
            <p className="mt-3 text-[11px] leading-4 text-muted/80">{strategy.disclaimer}</p>
            <Link
              href={`/vaults/detail?id=${strategy.strategy_id}`}
              className="mt-4 inline-flex rounded-full border border-edge px-3 py-1.5 text-xs font-medium text-ink hover:border-accent/50 hover:text-accent"
            >
              View strategy
            </Link>
          </article>
        ))}
      </div>
    </div>
  );
}

function Metric({ label, value, valueClass = "text-ink" }: { label: string; value: string; valueClass?: string }) {
  return (
    <div className="bg-card px-3 py-3">
      <div className="text-[10px] uppercase tracking-wider text-muted">{label}</div>
      <div className={`mt-1 font-mono text-sm font-semibold tabular-nums ${valueClass}`}>{value}</div>
    </div>
  );
}

function State({ text }: { text: string }) {
  return <div className="rounded-2xl border border-dashed border-edge bg-panel/50 px-5 py-14 text-center text-sm text-muted">{text}</div>;
}
