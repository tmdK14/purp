"use client";

import { Activity, ArrowLeft, Bot } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { ExploreAgent } from "@/lib/types";
import { useWallet } from "@/lib/wallet";

function PublicAgentDetail() {
  const params = useSearchParams();
  const id = Number(params.get("id"));
  const { token } = useWallet();
  const [agent, setAgent] = useState<ExploreAgent | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!id) return;
    api.exploreAgents()
      .then((rows) => setAgent(rows.find((row) => row.id === id) || null))
      .finally(() => setLoading(false));
  }, [id]);

  if (loading) return <div className="p-12 text-sm text-muted">Loading agent…</div>;
  if (!agent) return <div className="p-12 text-sm text-muted">This agent is not currently public.</div>;

  return (
    <div className="mx-auto w-full max-w-[1000px] px-4 py-7">
      <Link href="/" className="inline-flex items-center gap-1.5 text-xs text-muted hover:text-ink">
        <ArrowLeft className="size-3.5" /> Back to agents
      </Link>

      <header className="mt-6 flex flex-col gap-5 border-b border-edge pb-6 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex min-w-0 gap-3.5">
          <span className="flex size-12 shrink-0 items-center justify-center rounded-lg border border-edge bg-card text-accent"><Bot className="size-5" /></span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-xl font-semibold text-ink">{agent.name}</h1>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-edge px-2 py-0.5 text-[10px] text-ink">
                <span className={`size-1.5 rounded-full ${agent.status === "running" ? "bg-emerald-400" : "bg-amber-400"}`} />
                {agent.status === "running" ? "Trading" : "Paused"}
              </span>
            </div>
            <p className="mt-1 text-xs text-muted">launched by {agent.owner_label} · {agent.mode} managed sandbox</p>
            <p className="mt-3 max-w-2xl text-sm leading-relaxed text-muted">{agent.description}</p>
          </div>
        </div>
        <div className="flex shrink-0 gap-2">
          {token && <Link href={`/agents/?id=${agent.id}`} className="rounded-md border border-edge px-3 py-1.5 text-xs text-ink hover:border-accent/50">Open workspace</Link>}
          <Link href="/create" className="rounded-md bg-accent px-3 py-1.5 text-xs font-semibold text-black">Create agent</Link>
        </div>
      </header>

      <section className="grid grid-cols-2 border-b border-edge sm:grid-cols-4">
        <Metric label="Paper equity" value={`$${agent.equity_usd.toLocaleString(undefined, { maximumFractionDigits: 0 })}`} />
        <Metric label="Return" value={`${agent.net_return_pct > 0 ? "+" : ""}${(agent.net_return_pct * 100).toFixed(2)}%`} tone={agent.net_return_pct > 0 ? "text-emerald-400" : agent.net_return_pct < 0 ? "text-rose-400" : "text-ink"} />
        <Metric label="Max drawdown" value={`${(agent.max_drawdown_pct * 100).toFixed(2)}%`} />
        <Metric label="Trades" value={String(agent.trade_count)} />
      </section>

      <div className="grid gap-8 py-7 md:grid-cols-[minmax(0,1fr)_280px]">
        <section>
          <h2 className="font-mono text-[10px] uppercase tracking-wider text-muted">Strategy</h2>
          <p className="mt-3 text-sm leading-relaxed text-ink">{agent.strategy || agent.description}</p>
          <h2 className="mt-7 font-mono text-[10px] uppercase tracking-wider text-muted">Trading</h2>
          <div className="mt-3 flex flex-wrap gap-1.5">
            {agent.markets.map((market) => <span key={market} className="rounded border border-edge bg-card px-2 py-1 font-mono text-xs text-ink">{market}</span>)}
          </div>
        </section>
        <aside className="rounded-lg border border-edge bg-card p-4">
          <dl className="divide-y divide-edge text-xs">
            <Term label="Current side" value={agent.current_side} capitalize />
            <Term label="Risk" value={agent.risk_tier || "—"} capitalize />
            <Term label="Cadence" value={agent.cadence || "—"} />
            <Term label="Open positions" value={String(agent.open_positions)} />
            <Term label="Win rate" value={agent.win_rate == null ? "—" : `${(agent.win_rate * 100).toFixed(0)}%`} />
          </dl>
          <p className="mt-4 inline-flex items-center gap-1.5 text-[10px] text-muted"><Activity className="size-3" /> Public performance updates as the runtime evaluates.</p>
        </aside>
      </div>
    </div>
  );
}

export default function PublicAgentPage() {
  return <Suspense fallback={<div className="p-12 text-sm text-muted">Loading agent…</div>}><PublicAgentDetail /></Suspense>;
}

function Metric({ label, value, tone = "text-ink" }: { label: string; value: string; tone?: string }) {
  return <div className="border-r border-edge px-3 py-5 last:border-r-0"><p className="font-mono text-[9px] uppercase tracking-wider text-muted">{label}</p><p className={`mt-1.5 text-lg font-semibold tabular-nums ${tone}`}>{value}</p></div>;
}

function Term({ label, value, capitalize = false }: { label: string; value: string; capitalize?: boolean }) {
  return <div className="flex justify-between gap-3 py-2.5"><dt className="text-muted">{label}</dt><dd className={`text-right text-ink ${capitalize ? "capitalize" : ""}`}>{value}</dd></div>;
}
